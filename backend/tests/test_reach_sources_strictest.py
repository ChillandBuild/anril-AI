"""v9.2 P63: one Reach campaign from a saved group + a notebook scan + a file.

Consent stays per list. A number in two lists keeps the STRICTER consent (reach_audience.CONSENT_RANK), so a
"Not sure" row in any list keeps that number out of every list. Repeats are sent once. Said-stop, blocked and
opt-out checks still apply to every merged row. A campaign from ONE source behaves exactly as before.
Nothing is sent: the send function is a fake everywhere.
"""
import asyncio
import json
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from app.routes import upload
from app.services import reach_audience
from tests.fake_supabase import FakeSupabase

T1 = "tenant-1"
OWNER = {"tenant_id": T1, "role": "owner", "user_id": "u1", "permissions": []}
ANN, BOB, CAT, DEV = "+919000000001", "+919000000002", "+919000000003", "+919000000004"
NEW1, NEW2 = "+919888888881", "+919888888882"


def U(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "anril-reach-strictest:" + name))


def item(phone, source, name=None):
    return upload.BulkLeadItem(phone=phone, opt_in_source=source, name=name)


class _Picker:
    def __init__(self, tenant_id, **_kw):
        pass

    def next(self):
        return {"id": "n1", "meta_phone_number_id": "pn1"}

    async def record_sent(self, sender):
        pass

    def numbers_used_label(self):
        return "+910000000000"


class HelperTests(unittest.TestCase):
    def test_consent_rank_values(self):
        self.assertEqual(reach_audience.CONSENT_RANK, {
            "manual": 0, "offline_event": 1, "previous_enquiry": 1, "imported": 1,
            "website_form": 2, "click_to_wa_ad": 2})
        self.assertEqual(reach_audience.consent_rank(""), 0)
        self.assertEqual(reach_audience.consent_rank(None), 0)
        self.assertEqual(reach_audience.consent_rank("whatsapp"), 0)
        self.assertEqual(reach_audience.consent_rank(" Website_Form "), 2)

    def test_strictest_per_number_keeps_lowest_rank_in_first_seen_order(self):
        rows = [item("9000000001", "website_form", "a-file"), item(BOB, "website_form"),
                item("+91 90000 00001", "offline_event", "a-notebook"), item(CAT, "click_to_wa_ad")]
        out = reach_audience.strictest_per_number(rows)
        self.assertEqual([r.name for r in out][:1], ["a-notebook"])  # the stricter row, at the first position
        self.assertEqual([r.phone for r in out], ["+91 90000 00001", BOB, CAT])

    def test_ties_keep_the_first_seen_row(self):
        out = reach_audience.strictest_per_number([item(ANN, "offline_event", "first"), item(ANN, "imported", "second")])
        self.assertEqual([r.name for r in out], ["first"])

    def test_ties_keep_the_row_with_more_columns(self):
        # Fix wave (P63): a number in a group (Name/Phone only) AND a file keeps the file row on a tie, so its
        # file values ({{2}} -> course) are sent instead of "Customer".
        group_row = item(ANN, "imported", "group")
        file_row = upload.BulkLeadItem(phone="9000000001", name="file",
                                       opt_in_source="offline_event", extra_cols={"Name": "Ann", "course": "Yoga"})
        out = reach_audience.strictest_per_number([group_row, file_row], key=upload._normalize_phone)
        self.assertEqual([r.name for r in out], ["file"])
        self.assertEqual(out[0].extra_cols["course"], "Yoga")
        # Never changes which consent wins: a stricter group row still beats a richer file row.
        out = reach_audience.strictest_per_number([item(ANN, "offline_event", "group"),
                                                   upload.BulkLeadItem(phone=ANN, name="file", opt_in_source="website_form",
                                                                       extra_cols={"course": "Yoga"})])
        self.assertEqual([r.name for r in out], ["group"])
        out = reach_audience.strictest_per_number([item(ANN, "manual", "group"),
                                                   upload.BulkLeadItem(phone=ANN, name="file", opt_in_source="whatsapp",
                                                                       extra_cols={"course": "Yoga"})])
        self.assertEqual([r.opt_in_source for r in out], ["manual"])

    def test_not_sure_beats_an_unknown_source_of_the_same_rank(self):
        # "whatsapp" (a past chatter's own consent) and "manual" are both rank 0: the row that may NOT be
        # messaged wins the tie, so a Not-sure row always keeps the number out.
        out = reach_audience.strictest_per_number([item(ANN, "whatsapp"), item(ANN, "manual")])
        self.assertEqual([r.opt_in_source for r in out], ["manual"])
        out = reach_audience.strictest_per_number([item(ANN, "whatsapp"), item(ANN, "")])
        self.assertEqual([r.opt_in_source for r in out], [""])

    def test_rows_without_a_phone_are_kept_as_they_are(self):
        out = reach_audience.strictest_per_number([item("", "website_form"), item("abc", "manual"), item(ANN, "imported")])
        self.assertEqual(len(out), 3)

    def test_strictest_source(self):
        self.assertEqual(reach_audience.strictest_source(["website_form", "offline_event", "previous_enquiry"]),
                         "offline_event")
        self.assertEqual(reach_audience.strictest_source(["click_to_wa_ad", "website_form"]), "click_to_wa_ad")
        self.assertEqual(reach_audience.strictest_source([]), "")


class Base(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.group = U("group")
        self.db.rows("customer_groups").append({"id": self.group, "tenant_id": T1, "name": "Bought in 90 days",
                                                "kind": "picked"})

        def lead(name, phone, source, **extra):
            self.db.rows("leads").append({
                "id": U(name), "tenant_id": T1, "name": name, "phone": phone, "source": "whatsapp",
                "opt_in_source": source, "created_at": "2026-01-01T00:00:00+00:00", "deleted_at": None,
                "opted_out": None, "whatsapp_undeliverable": None, **extra})
            self.db.rows("customer_group_members").append({"group_id": self.group, "lead_id": U(name), "tenant_id": T1})

        lead("ann", ANN, "previous_enquiry")
        lead("bob", BOB, "website_form", opted_out=True)  # said stop
        lead("cat", CAT, None)                            # in the group with no consent recorded
        lead("dev", DEV, "website_form")
        self.patch = patch("app.routes.upload.get_supabase", return_value=self.db)
        self.patch.start()
        app.dependency_overrides[get_tenant_and_role] = lambda: OWNER
        app.dependency_overrides[get_tenant_id] = lambda: T1
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        self.patch.stop()

    def send(self, leads, **extra):
        body = {"leads": leads, "template_name": "diwali", "schedule_type": "now", **extra}
        with patch("app.routes.upload.template_status", return_value="APPROVED"), \
                patch("app.routes.upload.get_best_number", new=AsyncMock(return_value={"id": "n1"})), \
                patch("app.routes.upload.new_lead_score_and_segment", return_value=(10, "C")), \
                patch("app.routes.upload._execute_immediate_send", new=AsyncMock()) as run:
            res = self.client.post("/api/v1/upload/bulk-send", json=body)
        return res, run

    def really_run(self, kwargs):
        """Run the real send loop with the captured arguments and a fake Meta send. Returns who was messaged."""
        self.db.rows("scheduled_broadcasts").append({"id": kwargs["broadcast_id"], "tenant_id": T1, "status": "running"})
        fake = AsyncMock(return_value={"messages": [{"id": "wamid.1"}]})
        with patch("app.routes.upload.send_template_message", new=fake), \
                patch("app.routes.upload.SenderPicker", _Picker), \
                patch("app.routes.upload.new_lead_score_and_segment", return_value=(10, "C")):
            asyncio.run(upload._execute_immediate_send(**kwargs))
        return [c.kwargs["to_number"] for c in fake.call_args_list]


class MergeSendTests(Base):
    def test_not_sure_in_one_list_blocks_number(self):
        for leads in ([{"phone": NEW1, "opt_in_source": "website_form"}, {"phone": NEW1, "opt_in_source": "manual"}],
                      [{"phone": NEW1, "opt_in_source": "manual"}, {"phone": NEW1, "opt_in_source": "website_form"}]):
            res, run = self.send(leads, csv_file_name="list.csv + notebook (1)")
            self.assertEqual(res.status_code, 400, res.text)
            self.assertEqual(res.json()["detail"], "No eligible leads")
            run.assert_not_called()

    def test_not_sure_in_a_list_blocks_a_group_member(self):
        res, run = self.send([{"phone": DEV, "opt_in_source": "manual"}, {"phone": NEW1, "opt_in_source": "website_form"}],
                             group_id=self.group)
        self.assertEqual(res.status_code, 200, res.text)
        kw = run.call_args.kwargs
        self.assertNotIn(DEV, {l.phone for l in kw["eligible"]})
        self.assertIn(DEV, {l.phone for l in kw["rejected"]})

    def test_group_member_with_no_consent_is_not_sent_via_the_file(self):
        before = next(r for r in self.db.rows("leads") if r["phone"] == CAT).copy()
        res, run = self.send([{"phone": CAT, "opt_in_source": "website_form"}], group_id=self.group)
        self.assertEqual(res.status_code, 200, res.text)
        kw = run.call_args.kwargs
        self.assertNotIn(CAT, {l.phone for l in kw["eligible"]})
        self.assertNotIn(CAT, self.really_run(kw))
        # A group member is never re-saved as an "upload" (their source, name and score stay).
        self.assertEqual(next(r for r in self.db.rows("leads") if r["phone"] == CAT), before)

    def test_stricter_utility_beats_marketing(self):
        # Group says previous_enquiry, file says website_form: the utility consent is kept.
        res, run = self.send([{"phone": ANN, "opt_in_source": "website_form"}], group_id=self.group)
        self.assertEqual(res.status_code, 200, res.text)
        kept = [l for l in run.call_args.kwargs["eligible"] if l.phone == ANN]
        self.assertEqual([l.opt_in_source for l in kept], ["previous_enquiry"])
        # And the other way round: the stricter row wins even when it comes second.
        res, run = self.send([{"phone": DEV, "opt_in_source": "offline_event"}], group_id=self.group)
        kept = [l for l in run.call_args.kwargs["eligible"] if l.phone == DEV]
        self.assertEqual([l.opt_in_source for l in kept], ["offline_event"])

    def test_repeat_counted_once(self):
        res, run = self.send([{"phone": "9000000001", "opt_in_source": "offline_event"},   # notebook
                              {"phone": "+91 90000 00001", "opt_in_source": "website_form"}],  # file
                             group_id=self.group)
        self.assertEqual(res.status_code, 200, res.text)
        kw = run.call_args.kwargs
        self.assertEqual(sum(1 for l in kw["eligible"] if upload._normalize_phone(l.phone) == ANN), 1)
        self.assertEqual(self.really_run(kw).count(ANN), 1)

    def test_said_stop_group_member_not_sent_via_file(self):
        res, run = self.send([{"phone": BOB, "opt_in_source": "website_form"},
                              {"phone": NEW1, "opt_in_source": "website_form"}], group_id=self.group)
        self.assertEqual(res.status_code, 200, res.text)
        kw = run.call_args.kwargs
        self.assertFalse(kw["body"].include_opted_out)
        sent = self.really_run(kw)
        self.assertNotIn(BOB, sent)
        self.assertIn(NEW1, sent)
        row = next(r for r in self.db.rows("broadcast_recipients") if r["phone"] == BOB)
        self.assertEqual((row["send_status"], row["fail_reason"]), ("opted_out_skip", "globally_opted_out"))

    def test_said_stop_in_a_notebook_plus_file_list_is_not_sent(self):
        res, run = self.send([{"phone": BOB, "opt_in_source": "offline_event"},
                              {"phone": NEW1, "opt_in_source": "website_form"}])
        self.assertEqual(res.status_code, 200, res.text)
        self.assertNotIn(BOB, self.really_run(run.call_args.kwargs))

    def test_broadcast_opt_in_source_is_strictest(self):
        leads = [{"phone": NEW1, "opt_in_source": "website_form"}, {"phone": NEW2, "opt_in_source": "offline_event"}]
        res, _ = self.send(leads, schedule_type="scheduled", schedule_at="2099-01-02T06:00:00+00:00")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self.db.rows("scheduled_broadcasts")[0]["opt_in_source"], "offline_event")
        # Send now: the tracking row too.
        res, run = self.send(leads)
        self.assertEqual(res.status_code, 200, res.text)
        row = next(r for r in self.db.rows("scheduled_broadcasts") if r["id"] == run.call_args.kwargs["broadcast_id"])
        self.assertEqual(row["opt_in_source"], "offline_event")
        # History entry written by the send loop.
        self.really_run(run.call_args.kwargs)
        entry = json.loads(next(r for r in self.db.rows("app_settings") if r["key"] == "broadcast_history")["value"])[0]
        self.assertEqual(entry["opt_in_source"], "offline_event")

    def test_each_new_person_keeps_their_own_lists_consent(self):
        # Notebook "Not sure" rows are saved with no consent, never with the file's.
        res, _ = self.send([{"phone": NEW1, "opt_in_source": "website_form"}, {"phone": NEW2, "opt_in_source": "manual"}])
        self.assertEqual(res.status_code, 200, res.text)
        saved = {r["phone"]: r.get("opt_in_source") for r in self.db.rows("leads")}
        self.assertEqual(saved[NEW1], "website_form")
        self.assertIsNone(saved[NEW2])


class SingleSourceUnchangedTests(Base):
    """One list (one consent) or one group alone: the old flow, untouched."""

    def test_one_list_takes_the_old_path(self):
        leads = [{"phone": NEW1, "opt_in_source": "website_form", "name": "first"},
                 {"phone": "9888888881", "opt_in_source": "website_form", "name": "repeat"},
                 {"phone": NEW2, "opt_in_source": "website_form"}]
        with patch.object(reach_audience, "strictest_per_number", side_effect=AssertionError("merged")), \
                patch.object(reach_audience, "strictest_source", side_effect=AssertionError("merged")):
            res, run = self.send(leads)
        self.assertEqual(res.status_code, 200, res.text)
        kw = run.call_args.kwargs
        self.assertEqual([(l.phone, l.name) for l in kw["eligible"]], [(NEW1, "first"), (NEW2, None)])
        row = next(r for r in self.db.rows("scheduled_broadcasts") if r["id"] == kw["broadcast_id"])
        self.assertEqual(row["opt_in_source"], "website_form")

    def test_one_group_takes_the_old_path(self):
        with patch.object(reach_audience, "strictest_per_number", side_effect=AssertionError("merged")), \
                patch.object(reach_audience, "strictest_source", side_effect=AssertionError("merged")), \
                patch.object(reach_audience, "_lead_flags", side_effect=AssertionError("extra lookup")):
            res, run = self.send([], group_id=self.group)
        self.assertEqual(res.status_code, 200, res.text)
        kw = run.call_args.kwargs
        self.assertEqual([l.phone for l in kw["eligible"]], [ANN, DEV])
        self.assertEqual(kw["rejected"], [])
        row = next(r for r in self.db.rows("scheduled_broadcasts") if r["id"] == kw["broadcast_id"])
        self.assertEqual(row["opt_in_source"], "previous_enquiry")  # the first person's, as before

    def test_one_list_preview_takes_the_old_path(self):
        with patch.object(reach_audience, "strictest_per_number", side_effect=AssertionError("merged")):
            res = self.client.post("/api/v1/upload/reach-preview", json={
                "leads": [{"phone": NEW1, "opt_in_source": "website_form"}, {"phone": BOB, "opt_in_source": "website_form"}]})
        self.assertEqual(res.status_code, 200, res.text)
        b = res.json()
        self.assertEqual((b["audience"], b["in_audience"], b["said_stop"], b["will_get"]), ("list", 2, 1, 1))


class FailClosedTests(Base):
    """Fix round 1 ruling: the Send-now said-stop lookup fails closed for EVERY campaign, before any side effect."""

    def _broken_said_stop_lookup(self):
        from tests import fake_supabase
        real_eq = fake_supabase._Query.eq

        def eq(q, column, value):
            if q.name == "leads" and column == "opted_out":
                raise RuntimeError("database blip")
            return real_eq(q, column, value)
        return patch.object(fake_supabase._Query, "eq", eq)

    def _assert_refused(self, leads, **extra):
        before = json.dumps(self.db.rows("leads"), sort_keys=True)
        with self._broken_said_stop_lookup():
            res, run = self.send(leads, csv_file_path=f"{T1}/list.csv", **extra)
        self.assertEqual(res.status_code, 503, res.text)
        self.assertIn("Nothing was sent", res.json()["detail"])
        run.assert_not_called()
        self.assertEqual(json.dumps(self.db.rows("leads"), sort_keys=True), before)  # no lead saved
        self.assertEqual(self.db.rows("scheduled_broadcasts"), [])                   # no campaign row

    def test_single_list_lookup_error_sends_nothing(self):
        self._assert_refused([{"phone": NEW1, "opt_in_source": "website_form"}, {"phone": BOB, "opt_in_source": "website_form"}])

    def test_notebook_plus_file_lookup_error_sends_nothing(self):
        self._assert_refused([{"phone": NEW1, "opt_in_source": "offline_event"}, {"phone": NEW2, "opt_in_source": "website_form"}])

    def test_group_plus_list_lookup_error_sends_nothing(self):
        with patch.object(reach_audience, "_lead_flags", side_effect=RuntimeError("database blip")):
            res, run = self.send([{"phone": NEW1, "opt_in_source": "website_form"}], group_id=self.group)
        self.assertEqual(res.status_code, 503, res.text)
        run.assert_not_called()


class GroupMemberRepeatTests(Base):
    def add_insta_member(self):
        self.db.rows("leads").append({
            "id": U("eve"), "tenant_id": T1, "name": "eve", "phone": "+919000000005", "source": "instagram",
            "opt_in_source": "instagram", "created_at": "2026-01-01T00:00:00+00:00", "deleted_at": None,
            "opted_out": None, "whatsapp_undeliverable": None})
        self.db.rows("customer_group_members").append({"group_id": self.group, "lead_id": U("eve"), "tenant_id": T1})
        return "+919000000005"

    def test_preview_counts_said_stop_and_no_whatsapp_repeats_once(self):
        eve = self.add_insta_member()
        res = self.client.post("/api/v1/upload/reach-preview", json={"group_id": self.group, "leads": [
            {"phone": BOB, "opt_in_source": "website_form"},     # said stop in the group
            {"phone": eve, "opt_in_source": "website_form"},     # in the group with no WhatsApp number
            {"phone": NEW1, "opt_in_source": "website_form"}]})
        self.assertEqual(res.status_code, 200, res.text)
        b = res.json()
        # 5 members (ann, bob, cat, dev, eve) + NEW1 = 6 people, each counted once.
        self.assertEqual((b["in_audience"], b["said_stop"], b["no_number"], b["no_opt_in"], b["will_get"]), (6, 1, 0, 1, 4))
        self.assertEqual(b["in_audience"], sum(b[k] for k in
                         ("said_stop", "no_opt_in", "no_number", "blocked", "negative_reply", "over_cap", "will_get")))

    def test_said_stop_or_no_whatsapp_member_in_a_list_is_not_resaved(self):
        eve = self.add_insta_member()
        before = {r["phone"]: dict(r) for r in self.db.rows("leads")}
        res, run = self.send([{"phone": BOB, "opt_in_source": "manual"}, {"phone": eve, "opt_in_source": "manual"},
                              {"phone": NEW1, "opt_in_source": "website_form"}], group_id=self.group)
        self.assertEqual(res.status_code, 200, res.text)
        after = {r["phone"]: r for r in self.db.rows("leads")}
        self.assertEqual(after[BOB], before[BOB])
        self.assertEqual(after[eve], before[eve])
        self.assertIn(BOB, run.call_args.kwargs["all_opted_out_phones"])

    def test_messy_phone_matches_like_the_send(self):
        # "90000 00003 (mob)" is cat (in the group, no consent): the file row must not reach her.
        res, run = self.send([{"phone": "90000 00003 (mob)", "opt_in_source": "website_form"}], group_id=self.group)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertNotIn(CAT, {upload._normalize_phone(l.phone) for l in run.call_args.kwargs["eligible"]})
        # The preview merges "98765 43210 (mob)" with its other spelling, and the Not-sure row wins.
        res = self.client.post("/api/v1/upload/reach-preview", json={"leads": [
            {"phone": "98765 43210 (mob)", "opt_in_source": "manual"},
            {"phone": "+919876543210", "opt_in_source": "website_form"}]})
        b = res.json()
        self.assertEqual((b["in_audience"], b["no_opt_in"], b["no_number"], b["will_get"]), (1, 1, 0, 0))


GROUP2 = {"group": {"id": "g1", "name": "Bought in 90 days", "kind": "picked"}, "members": 2, "stopped": 0, "no_whatsapp": 0,
          "people": [{"phone": "+919800000001", "name": "Priya", "opt_in_source": "website_form", "opted_in": True},
                     {"phone": "+919800000002", "name": "Meena", "opt_in_source": "previous_enquiry", "opted_in": True}]}


class PreviewMergeTests(Base):
    def test_preview_counts_after_merge(self):
        seen = {}

        def numbers(db, tenant_id, people, **kw):
            seen["people"] = people
            keys = {reach_audience.phone_key(p["phone"]) for p in people}
            return {"total": len(keys), "invalid": 0, "no_opt_in": sum(1 for p in people if not p["opted_in"]),
                    "said_stop": 1, "negative_reply": 0, "blocked": 0, "over_cap": 0,
                    "will_get": sum(1 for p in people if p["opted_in"]) - 1,
                    "weekly_limit": 2, "week_start": "2026-11-29", "week_end": "2026-12-05",
                    "over_limit_people": [], "rate_inr": 0.86, "cost_inr": 0.0}

        leads = [{"phone": "9800000002", "opt_in_source": "website_form"},     # repeat of Meena
                 {"phone": "+919800000009", "opt_in_source": "offline_event"},
                 {"phone": "+919800000010", "opt_in_source": "website_form"}]
        with patch.object(upload, "_resolve_group_or_http", return_value=GROUP2), \
                patch.object(upload.reach_audience, "preview_numbers", side_effect=numbers):
            res = self.client.post("/api/v1/upload/reach-preview", json={"group_id": "g1", "leads": leads})
        self.assertEqual(res.status_code, 200, res.text)
        out = res.json()
        self.assertEqual((out["audience"], out["from_list"], out["in_audience"], out["said_stop"]), ("group+list", 3, 4, 1))
        self.assertEqual(len(seen["people"]), 4)  # the repeat is checked once
        meena = [p for p in seen["people"] if reach_audience.phone_key(p["phone"]) == "919800000002"]
        self.assertEqual(len(meena), 1)

    def test_preview_not_sure_row_counts_as_no_opt_in_everywhere(self):
        res = self.client.post("/api/v1/upload/reach-preview", json={
            "leads": [{"phone": NEW1, "opt_in_source": "website_form"}, {"phone": NEW1, "opt_in_source": "manual"},
                      {"phone": NEW2, "opt_in_source": "offline_event"}]})
        self.assertEqual(res.status_code, 200, res.text)
        b = res.json()
        self.assertEqual((b["in_audience"], b["no_opt_in"], b["will_get"]), (2, 1, 1))

    def test_preview_group_member_without_consent_blocks_the_file_row(self):
        res = self.client.post("/api/v1/upload/reach-preview", json={
            "group_id": self.group, "leads": [{"phone": CAT, "opt_in_source": "website_form"},
                                              {"phone": NEW1, "opt_in_source": "website_form"}]})
        self.assertEqual(res.status_code, 200, res.text)
        b = res.json()
        # Group: 4 members (bob said stop, cat no consent); list adds NEW1 only.
        self.assertEqual((b["in_audience"], b["no_opt_in"], b["will_get"]), (5, 1, 3))


if __name__ == "__main__":
    unittest.main()
