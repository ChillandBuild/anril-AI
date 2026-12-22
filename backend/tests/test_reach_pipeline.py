"""Reach routes and send loop with a Customers group or an uploaded list, on the fake database:
the confirm preview, group sends reusing the pipeline, the weekly-limit / blocked skips,
the History numbers (skipped, paid within 7 days) and permissions."""
import asyncio
import json
import sys
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.config import settings
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from app.routes import upload
from tests.fake_supabase import FakeSupabase

T1, T2 = "tenant-1", "tenant-2"
OWNER = {"tenant_id": T1, "role": "owner", "user_id": "u1", "permissions": []}
REACH_ONLY = {"tenant_id": T1, "role": "staff", "user_id": "u2", "permissions": ["outbound_leads.manage"]}
REACH_AND_DEALS = {**REACH_ONLY, "permissions": ["outbound_leads.manage", "leads.view", "deals.view"]}


def U(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "anril-reach-pipe:" + name))


def now_iso(**delta) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat()


def day_time_iso(days: int, hour_ist: int = 11) -> str:
    """`days` from today at `hour_ist` India time: a schedule time inside 9 AM-9 PM whatever the clock says."""
    ist = timezone(timedelta(hours=5, minutes=30))
    day = datetime.now(ist).date() + timedelta(days=days)
    return datetime(day.year, day.month, day.day, hour_ist, 0, tzinfo=ist).isoformat()


class _Picker:
    def __init__(self, tenant_id, **_kw):
        self.sent = []

    def next(self):
        return {"id": "n1", "meta_phone_number_id": "pn1"}

    async def record_sent(self, sender):
        pass

    def numbers_used_label(self):
        return "+910000000000"


class ReachBase(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.group = U("group")
        self.db.rows("customer_groups").append({"id": self.group, "tenant_id": T1, "name": "Insta Hot", "kind": "picked"})
        self.db.rows("customer_groups").append({"id": U("theirs"), "tenant_id": T2, "name": "Theirs", "kind": "picked"})

        def lead(name, phone, **extra):
            self.db.rows("leads").append({
                "id": U(name), "tenant_id": T1, "name": name, "phone": phone, "source": "whatsapp",
                "opt_in_source": "website", "created_at": "2026-01-01T00:00:00+00:00", "deleted_at": None,
                "opted_out": None, "whatsapp_undeliverable": None, **extra})
            self.db.rows("customer_group_members").append({"group_id": self.group, "lead_id": U(name), "tenant_id": T1})

        lead("ann", "+919000000001")
        lead("bob", "+919000000002", opted_out=True)
        lead("cat", "+919000000003", opt_in_source=None)
        lead("dev", "+919000000004", blocked_at="2026-11-01")
        lead("eli", "+919000000005")
        lead("fay", "+919000000006")
        # eli already got two Reach campaigns this week.
        for b in ("b1", "b2"):
            self.db.rows("broadcast_recipients").append({
                "id": str(uuid.uuid4()), "tenant_id": T1, "broadcast_id": b, "phone": "+919000000005",
                "send_status": "sent", "created_at": now_iso(seconds=-5)})
        self.ctx = OWNER
        self.patches = [patch("app.routes.upload.get_supabase", return_value=self.db)]
        for p in self.patches:
            p.start()
        app.dependency_overrides[get_tenant_and_role] = lambda: self.ctx
        app.dependency_overrides[get_tenant_id] = lambda: T1
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        for p in self.patches:
            p.stop()


class PreviewTests(ReachBase):
    def post(self, body):
        return self.client.post("/api/v1/upload/reach-preview", json=body)

    def test_group_preview_lists_who_is_left_out_and_the_cost(self):
        with patch.object(settings, "meta_marketing_rate_inr", 0.8631):
            res = self.post({"group_id": self.group})
        self.assertEqual(res.status_code, 200, res.text)
        b = res.json()
        self.assertEqual(b["audience"], "group")
        self.assertEqual(b["group"]["name"], "Insta Hot")
        self.assertEqual((b["in_audience"], b["said_stop"], b["no_opt_in"], b["blocked"], b["over_cap"], b["will_get"]),
                         (6, 1, 1, 1, 1, 2))
        self.assertEqual(b["weekly_limit"], 2)
        self.assertNotIn("monthly_limit", b)
        self.assertRegex(b["week_start"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertRegex(b["week_end"], r"^\d{4}-\d{2}-\d{2}$")
        # Said-stop bob is now a person the sender can pick (first), then eli over the weekly limit.
        self.assertEqual(b["left_out_people"], [{"phone": "919000000002", "name": "bob", "reasons": {"said_stop": "all"}},
                                                {"phone": "919000000005", "name": "eli", "reasons": {"weekly_limit": 2}}])
        self.assertEqual((b["rate_inr"], b["cost_inr"]), (0.8631, round(2 * 0.8631, 2)))
        # Every person is in exactly one bucket.
        self.assertEqual(b["in_audience"], sum(b[k] for k in
                         ("said_stop", "no_opt_in", "no_number", "blocked", "negative_reply", "no_reply", "over_cap", "will_get")))

    def test_uploaded_list_preview_applies_the_same_cap_and_blocked_rules(self):
        leads = [{"phone": p, "opt_in_source": "website"} for p in ("+919000000005", "+919000000004", "+919777777777")]
        b = self.post({"leads": leads}).json()
        self.assertEqual((b["audience"], b["over_cap"], b["blocked"], b["will_get"]), ("list", 1, 1, 1))

    def test_preview_uses_the_clients_own_number(self):
        self.db.rows("app_settings").append(
            {"tenant_id": T1, "key": "reach_weekly_limit", "value": "3", "is_secret": False})
        b = self.post({"group_id": self.group}).json()
        self.assertEqual(b["weekly_limit"], 3)
        self.assertEqual(b["over_cap"], 0)
        self.assertEqual([p["phone"] for p in b["left_out_people"]], ["919000000002"])   # only said-stop bob

    def test_uploaded_contact_over_the_limit_is_listed_with_the_csv_name(self):
        for bid in ("b1", "b2"):
            self.db.rows("broadcast_recipients").append({
                "id": str(uuid.uuid4()), "tenant_id": T1, "broadcast_id": bid, "phone": "+919888888888",
                "send_status": "sent", "created_at": now_iso(seconds=-5)})
        leads = [{"phone": "+919888888888", "name": "Zed From Csv", "opt_in_source": "website"}]
        b = self.post({"leads": leads}).json()
        self.assertEqual(b["left_out_people"],
                         [{"phone": "919888888888", "name": "Zed From Csv", "reasons": {"weekly_limit": 2}}])

    def test_another_tenants_group_is_not_found(self):
        self.assertEqual(self.post({"group_id": U("theirs")}).status_code, 404)

    def test_a_group_needs_customers_access(self):
        self.ctx = REACH_ONLY
        res = self.post({"group_id": self.group})
        self.assertEqual(res.status_code, 403)
        self.assertIn("Customers", res.json()["detail"])
        self.ctx = REACH_AND_DEALS
        self.assertEqual(self.post({"group_id": self.group}).status_code, 200)


class GroupSendTests(ReachBase):
    def send(self, **extra):
        body = {"leads": [], "template_name": "diwali", "schedule_type": "now", "group_id": self.group, **extra}
        with patch("app.routes.upload.template_status", return_value="APPROVED"), \
                patch("app.routes.upload.get_best_number", new=AsyncMock(return_value={"id": "n1"})), \
                patch("app.routes.upload._execute_immediate_send", new=AsyncMock()) as run:
            res = self.client.post("/api/v1/upload/bulk-send", json=body)
        return res, run

    def test_group_people_go_through_the_same_pipeline_without_a_lead_upsert(self):
        before = json.dumps(self.db.rows("leads"), sort_keys=True)
        res, run = self.send()
        self.assertEqual(res.status_code, 200, res.text)
        kw = run.call_args.kwargs
        # Opted in only (ann, bob, dev, eli, fay); no-opt-in cat is left out up front. Said-stop bob stays in so
        # he can be picked, and is skipped by the send-time rule unless he is.
        self.assertEqual({l.phone for l in kw["eligible"]},
                         {"+919000000001", "+919000000002", "+919000000004", "+919000000005", "+919000000006"})
        self.assertEqual(kw["rejected"], [])
        self.assertEqual(kw["phone_to_lead_id"]["+919000000001"], U("ann"))
        self.assertEqual(kw["skip_reasons"], {"919000000002": "globally_opted_out", "919000000004": "blocked",
                                              "919000000005": "weekly_limit"})
        self.assertEqual(kw["body"].csv_file_name, "Group: Insta Hot")
        # Customers keep their source, name and score: nothing was re-saved as an "upload".
        self.assertEqual(json.dumps(self.db.rows("leads"), sort_keys=True), before)

    def test_an_uploaded_list_added_to_a_group_keeps_its_own_consent(self):
        # v9.2: one campaign from a group + an uploaded list. The group's people are still read here;
        # the list's rows are sent like any uploaded list, so a row with no real consent is dropped.
        res, run = self.send(leads=[{"phone": "+919888888888", "opt_in_source": "website"},
                                    {"phone": "+919777777777", "opt_in_source": "manual"}])
        self.assertEqual(res.status_code, 200, res.text)
        sent = {l.phone for l in run.call_args.kwargs["eligible"]}
        self.assertIn("+919888888888", sent)
        self.assertNotIn("+919777777777", sent)
        self.assertEqual(len(sent), 6)  # the group's 5 people, read on the server, plus the one consented row

    def test_a_said_stop_group_member_can_be_picked(self):
        res, run = self.send(picks=["+91 90000 00002"])
        self.assertEqual(res.status_code, 200, res.text)
        kw = run.call_args.kwargs
        bob = next(l for l in kw["eligible"] if l.phone == "+919000000002")
        self.assertEqual(bob.send_anyway, ["said_stop"])
        self.assertNotIn("919000000002", kw["skip_reasons"])

    def test_another_tenants_group_is_refused(self):
        res, run = self.send(group_id=U("theirs"))
        self.assertEqual(res.status_code, 404)
        run.assert_not_called()

    def test_a_scheduled_group_send_keeps_the_group_label_and_people(self):
        res, _ = self.send(schedule_type="scheduled", schedule_at=day_time_iso(1))
        self.assertEqual(res.status_code, 200, res.text)
        row = self.db.rows("scheduled_broadcasts")[0]
        self.assertEqual(row["csv_file_name"], "Group: Insta Hot")
        self.assertEqual(len(row["leads_json"]), 5)


class SendLoopTests(ReachBase):
    def run_send(self, leads):
        body = upload.BulkSendRequest(leads=leads, template_name="diwali", schedule_type="now")
        phones = [l.phone for l in leads]
        skips = upload.reach_audience.send_time_skips(self.db, T1, phones, exclude_broadcast_id="live",
                                                      send_anyway=upload.reach_audience.stored_picks(leads))
        self.db.rows("scheduled_broadcasts").append({"id": "live", "tenant_id": T1, "status": "running"})
        send = AsyncMock(return_value={"messages": [{"id": "wamid.1"}]})
        with patch("app.routes.upload.send_template_message", new=send), \
                patch("app.routes.upload.SenderPicker", _Picker), \
                patch("app.routes.upload.new_lead_score_and_segment", return_value=(10, "C")):
            asyncio.run(upload._execute_immediate_send(
                tenant_id=T1, broadcast_id="live", broadcast_timestamp=datetime.now(timezone.utc), body=body,
                eligible=leads, rejected=[], invalid_leads=[], all_phones=phones,
                phone_to_lead_id={l.phone: None for l in leads}, phone_to_lead_name={},
                tpl_body="", tpl_lang="en", tpl_header={}, _has_fail_reason=True, skip_reasons=skips))
        return send

    def test_capped_and_blocked_people_are_skipped_not_sent_and_not_failed(self):
        leads = [upload.BulkLeadItem(phone=p, opt_in_source="website")
                 for p in ("+919000000001", "+919000000004", "+919000000005")]
        send = self.run_send(leads)
        self.assertEqual([c.kwargs["to_number"] for c in send.call_args_list], ["+919000000001"])
        rows = {r["phone"]: r for r in self.db.rows("broadcast_recipients") if r["broadcast_id"] == "live"}
        self.assertEqual(rows["+919000000001"]["send_status"], "sent")
        self.assertEqual((rows["+919000000005"]["send_status"], rows["+919000000005"]["fail_reason"]),
                         ("opted_out_skip", "weekly_limit"))
        self.assertEqual(rows["+919000000004"]["fail_reason"], "blocked")
        result = json.loads(self.db.rows("scheduled_broadcasts")[0]["result"])
        self.assertEqual((result["sent"], result["failed"], result["skipped_weekly_limit"], result["skipped_blocked"]),
                         (1, 0, 1, 1))
        entry = json.loads(next(r for r in self.db.rows("app_settings") if r["key"] == "broadcast_history")["value"])[0]
        self.assertEqual((entry["sent"], entry["failed"], entry["skipped_weekly_limit"], entry["skipped_blocked"]),
                         (1, 0, 1, 1))

    def test_the_classifier_counts_skips_apart_from_failures_and_opt_outs(self):
        self.run_send([upload.BulkLeadItem(phone=p, opt_in_source="website")
                       for p in ("+919000000001", "+919000000004", "+919000000005")])
        out = upload._classify_broadcast_outcomes(self.db, T1, "live", now_iso())
        c = out["counts"]
        self.assertEqual((c["sent"], c["failed"], c["opted_out"], c["skipped_weekly_limit"], c["skipped_blocked"]),
                         (1, 0, 0, 1, 1))
        self.assertEqual(out["failures"], [])

    def test_the_classifier_counts_weekly_and_old_monthly_skips_apart(self):
        for phone, why in (("+919000000011", "weekly_limit"), ("+919000000012", "monthly_limit")):
            self.db.rows("broadcast_recipients").append({
                "id": str(uuid.uuid4()), "tenant_id": T1, "broadcast_id": "old", "phone": phone,
                "send_status": "opted_out_skip", "fail_reason": why, "created_at": now_iso(seconds=-5)})
        c = upload._classify_broadcast_outcomes(self.db, T1, "old", now_iso())["counts"]
        self.assertEqual((c["skipped_weekly_limit"], c["skipped_monthly_limit"]), (1, 1))
        self.assertEqual((c["failed"], c["opted_out"], c["sent"]), (0, 0, 0))

    def test_tag_stats_skip_weekly_limit_rows(self):
        from app.routes import tags
        self.db.rows("broadcast_tags").append({"id": "tag1", "tenant_id": T1, "name": "Diwali"})
        for i, (status, why) in enumerate((("sent", None), ("opted_out_skip", "weekly_limit"),
                                           ("opted_out_skip", "monthly_limit"), ("opted_out_skip", "blocked"),
                                           ("failed", None))):
            self.db.rows("broadcast_recipients").append({
                "id": f"tg{i}", "tenant_id": T1, "broadcast_id": "bt", "tag_id": "tag1", "lead_id": None,
                "phone": f"+91900000020{i}", "send_status": status, "fail_reason": why,
                "created_at": now_iso(seconds=-5)})
        with patch("app.routes.tags.get_supabase", return_value=self.db):
            row = tags.get_tag_stats(tenant_id=T1)["data"][0]
        # Only the real attempts count: the sent one and the failed one; the three skips are not attempts.
        self.assertEqual((row["total_sent"], row["failed"], row["opted_out"]), (2, 1, 0))


class PicksTests(ReachBase):
    """Confirm-step picks: people over the weekly limit that the client chose to send to anyway."""

    def over_people(self, n):
        phones = [f"+9190000001{i:02d}" for i in range(n)]
        for phone in phones:
            for b in ("b1", "b2"):
                self.db.rows("broadcast_recipients").append({
                    "id": str(uuid.uuid4()), "tenant_id": T1, "broadcast_id": b, "phone": phone,
                    "send_status": "sent", "created_at": now_iso(seconds=-5)})
        return phones

    def post(self, phones, picks, lead_extra=None, run_loop=True, send=None, **extra):
        """The real bulk_send; the send loop runs for real (Meta call faked) unless run_loop is False."""
        body = {"leads": [{"phone": p, "opt_in_source": "website", **(lead_extra or {})} for p in phones],
                "template_name": "diwali", "schedule_type": "now", "picks": picks, **extra}
        send = send or AsyncMock(return_value={"messages": [{"id": "wamid.1"}]})
        held = {}
        with patch("app.routes.upload.template_status", return_value="APPROVED"), \
                patch("app.routes.upload.get_best_number", new=AsyncMock(return_value={"id": "n1"})), \
                patch("app.routes.upload.send_template_message", new=send), \
                patch("app.routes.upload.SenderPicker", _Picker), \
                patch("app.routes.upload.new_lead_score_and_segment", return_value=(10, "C")), \
                patch("app.routes.upload.asyncio.create_task", side_effect=lambda c: held.setdefault("c", c)):
            res = self.client.post("/api/v1/upload/bulk-send", json=body)
            self.assertEqual(res.status_code, 200, res.text)
            if run_loop and "c" in held:
                asyncio.run(held["c"])
        return res.json(), send

    def test_picked_people_over_the_limit_are_sent_and_the_rest_skipped(self):
        phones = self.over_people(3)
        out, send = self.post(phones, [phones[0], phones[1]])
        self.assertEqual(sorted(c.kwargs["to_number"] for c in send.call_args_list), sorted(phones[:2]))
        bid = out["broadcast_id"]
        rows = {r["phone"]: r for r in self.db.rows("broadcast_recipients") if r["broadcast_id"] == bid}
        self.assertEqual((rows[phones[2]]["send_status"], rows[phones[2]]["fail_reason"]),
                         ("opted_out_skip", "weekly_limit"))
        result = json.loads(next(r for r in self.db.rows("scheduled_broadcasts") if r["id"] == bid)["result"])
        self.assertEqual((result["sent"], result["skipped_weekly_limit"]), (2, 1))

    def test_send_now_keeps_no_score_for_a_send_that_failed_before_the_run_ended(self):
        from app.routes import webhook
        for n, phone in enumerate(("+919000000071", "+919000000072")):
            self.db.rows("leads").append({"id": U(f"fail{n}"), "tenant_id": T1, "phone": phone, "deleted_at": None,
                                          "opt_in_source": "website"})

        async def reply(*, to_number, **_kw):
            if to_number.endswith("2"):   # the first one's failure arrives while the run is still sending
                webhook._apply_status_updates(self.db, T1, [
                    {"id": "wamid.71", "status": "failed", "errors": [{"code": 131042}]}])
            return {"messages": [{"id": "wamid." + to_number[-2:]}]}

        out, send = self.post(["+919000000071", "+919000000072"], [], send=AsyncMock(side_effect=reply))
        self.assertEqual(send.await_count, 2)
        scored = [r["lead_id"] for r in self.db.rows("broadcast_lead_scores") if r["broadcast_id"] == out["broadcast_id"]]
        self.assertEqual(scored, [U("fail1")])

    def test_a_pick_in_another_spelling_still_counts(self):
        # eli (+919000000005) is already over the limit in the base fixture; the CSV spells her differently.
        _, send = self.post(["09000000005"], ["+91 90000 00005"])
        self.assertEqual(send.await_count, 1)
        # Control: the same person with no pick is skipped.
        _, send = self.post(["09000000005"], [])
        self.assertEqual(send.await_count, 0)

    def test_a_browser_sent_per_person_flag_is_ignored(self):
        phones = self.over_people(1)
        _, send = self.post(phones, [], lead_extra={"send_anyway": ["weekly_limit"]})
        self.assertEqual(send.await_count, 0)

    def test_scheduled_leads_json_carries_the_pick(self):
        phones = self.over_people(2)
        self.post(phones, [phones[1]], run_loop=False, schedule_type="scheduled", schedule_at=day_time_iso(1))
        flags = {l["phone"]: l["send_anyway"] for l in self.db.rows("scheduled_broadcasts")[0]["leads_json"]}
        self.assertEqual(flags, {phones[0]: [], phones[1]: ["weekly_limit"]})

    def test_a_pick_stores_every_reason_the_person_has_now(self):
        self.db.rows("leads").append({"id": "nz", "tenant_id": T1, "phone": "+919000000301", "deleted_at": None,
                                      "broadcast_negative_reply_at": "2026-11-01T00:00:00+00:00",
                                      "outbound_no_reply_count": 4})
        self.post(["+919000000301"], ["+919000000301"], run_loop=False, schedule_type="scheduled",
                  schedule_at=day_time_iso(1))
        self.assertEqual(self.db.rows("scheduled_broadcasts")[0]["leads_json"][0]["send_anyway"],
                         ["said_no", "no_reply"])

    def test_said_no_and_not_replying_people_are_skipped_on_send_now_unless_picked(self):
        for phone, extra in (("+919000000311", {"broadcast_negative_reply_at": "2026-11-01T00:00:00+00:00"}),
                             ("+919000000312", {"outbound_no_reply_count": 3}),
                             ("+919000000313", {"outbound_no_reply_count": 5})):
            self.db.rows("leads").append({"id": phone, "tenant_id": T1, "phone": phone, "deleted_at": None, **extra})
        out, send = self.post(["+919000000311", "+919000000312", "+919000000313"], ["+919000000313"])
        self.assertEqual([c.kwargs["to_number"] for c in send.call_args_list], ["+919000000313"])
        rows = {r["phone"]: r["fail_reason"] for r in self.db.rows("broadcast_recipients")
                if r["broadcast_id"] == out["broadcast_id"] and r["send_status"] == "opted_out_skip"}
        self.assertEqual(rows, {"+919000000311": "said_no", "+919000000312": "no_reply"})
        result = json.loads(next(r for r in self.db.rows("scheduled_broadcasts") if r["id"] == out["broadcast_id"])["result"])
        self.assertEqual((result["sent"], result["failed"], result["skipped_not_picked"]), (1, 0, 2))

    def test_deferred_leads_keep_the_pick(self):
        class _Empty(_Picker):
            def next(self):
                return None
        leads = [upload.BulkLeadItem(phone="+919000000101", opt_in_source="website", send_anyway=["weekly_limit"])]
        body = upload.BulkSendRequest(leads=leads, template_name="diwali", schedule_type="now")
        self.db.rows("scheduled_broadcasts").append({"id": "live", "tenant_id": T1, "status": "running"})
        with patch("app.routes.upload.SenderPicker", _Empty), \
                patch("app.routes.upload.next_send_time", return_value=datetime.now(timezone.utc)), \
                patch("app.routes.upload.send_template_message", new=AsyncMock()):
            asyncio.run(upload._execute_immediate_send(
                tenant_id=T1, broadcast_id="live", broadcast_timestamp=datetime.now(timezone.utc), body=body,
                eligible=leads, rejected=[], invalid_leads=[], all_phones=["+919000000101"],
                phone_to_lead_id={}, phone_to_lead_name={},
                tpl_body="", tpl_lang="en", tpl_header={}, _has_fail_reason=True))
        later = [r for r in self.db.rows("scheduled_broadcasts") if r["id"] != "live"]
        self.assertEqual(len(later), 1)
        self.assertEqual(later[0]["leads_json"][0]["send_anyway"], ["weekly_limit"])


class SendNowPushbackTests(ReachBase):
    run_send = SendLoopTests.run_send

    def test_send_now_stops_at_50_when_too_many_say_stop(self):
        """v9.2 #118: the Send Now loop has the same push-back stop as scheduled sends."""
        leads = [upload.BulkLeadItem(phone=f"+91980000{i:04d}", opt_in_source="website") for i in range(60)]
        bad = {"sent": 50, "said_stop": 3, "stopped_marketing": 0, "rate": 0.06}
        with patch("app.services.reach_quality.MIN_SENT", 50), \
                patch("app.services.reach_quality.live_pushback", return_value=bad) as live, \
                patch("app.services.reach_quality.stop_rest") as stop:
            send = self.run_send(leads)
        self.assertEqual(send.await_count, 50)
        live.assert_called_once()
        stop.assert_called_once()
        row = self.db.rows("scheduled_broadcasts")[0]
        self.assertEqual(row["status"], "aborted")
        self.assertEqual(json.loads(row["result"])["note"], "stopped_pushback")

    def test_send_now_carries_on_when_the_check_fails(self):
        leads = [upload.BulkLeadItem(phone=f"+91980000{i:04d}", opt_in_source="website") for i in range(55)]
        with patch("app.services.reach_quality.live_pushback", side_effect=RuntimeError("db down")):
            send = self.run_send(leads)
        self.assertEqual(send.await_count, 55)


class HistoryTests(ReachBase):
    def setUp(self):
        super().setUp()
        sent_at = datetime.now(timezone.utc) - timedelta(days=2)
        self.db.rows("app_settings").append({"tenant_id": T1, "key": "broadcast_history", "value": json.dumps([
            {"broadcast_id": "h1", "timestamp": sent_at.isoformat(), "template_name": "t", "sent": 3,
             "csv_file_name": "Group: Insta Hot"},
            {"broadcast_id": "h2", "timestamp": sent_at.isoformat(), "template_name": "t", "sent": 0},
        ])})
        self.db.rows("broadcast_recipients").append({
            "id": "r1", "tenant_id": T1, "broadcast_id": "h1", "lead_id": U("ann"), "phone": "+919000000001",
            "send_status": "sent", "created_at": sent_at.isoformat()})
        self.db.rows("deals").append({
            "id": "d1", "tenant_id": T1, "lead_id": U("ann"), "stage": "won", "total_paise": 4150000,
            "won_at": (sent_at + timedelta(days=1)).isoformat(), "created_at": sent_at.isoformat()})

    def history(self):
        return {h["broadcast_id"]: h for h in self.client.get("/api/v1/upload/history").json()["data"]}

    def test_an_owner_sees_the_count_and_the_rupees(self):
        h = self.history()["h1"]
        self.assertEqual((h["paid_count"], h["paid_amount_inr"], h["paid_window_open"]), (1, 41500, True))
        self.assertEqual((h["audience_type"], h["group_name"]), ("group", "Insta Hot"))
        self.assertNotIn("paid_count", self.history()["h2"])   # nothing was sent: no figure

    def test_without_deals_view_only_the_count_is_returned(self):
        self.ctx = {**REACH_ONLY, "permissions": ["outbound_leads.view"]}
        h = self.history()["h1"]
        self.assertEqual(h["paid_count"], 1)
        self.assertNotIn("paid_amount_inr", h)

    def test_with_deals_view_the_rupees_are_returned(self):
        self.ctx = {**REACH_ONLY, "permissions": ["outbound_leads.view", "deals.view"]}
        self.assertEqual(self.history()["h1"]["paid_amount_inr"], 41500)

    def test_a_direct_call_from_the_operator_console_still_works(self):
        out = asyncio.run(upload.get_broadcast_history(tenant_id=T1))
        self.assertEqual(len(out["data"]), 2)
        self.assertNotIn("paid_count", out["data"][0])


if __name__ == "__main__":
    unittest.main()
