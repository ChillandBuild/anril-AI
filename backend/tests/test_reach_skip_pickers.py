"""One skip rule for every Reach send (services/reach_audience.py), used by the confirm step, Send now and the
scheduled / drip runner alike. Each person gets at most one reason, in this order: blocked, said stop (all
messages or this tag), said no to an earlier offer, no reply to their last 3 messages, over the weekly limit.
Every reason but blocked can be picked on Confirm; a pick covers only the reasons the person had when picked.
"""
import asyncio
import json
import sys
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import broadcast_executor as ex
from app.services import reach_audience as ra
from tests.fake_supabase import FakeSupabase

T1, T2 = "tenant-1", "tenant-2"
NOW = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)   # Friday; the IST week began 2026-11-15


def _lead(db, phone, tenant=T1, **extra):
    db.rows("leads").append({"id": f"L{phone[-3:]}{tenant[-1]}", "tenant_id": tenant, "phone": phone,
                             "name": f"N{phone[-2:]}", "deleted_at": None, **extra})


def _sent_this_week(db, phone, n, at=None):
    at = at or (NOW - timedelta(days=1))
    for i in range(n):
        db.rows("broadcast_recipients").append({"id": str(uuid.uuid4()), "tenant_id": T1, "broadcast_id": f"b{i}",
                                                "phone": phone, "send_status": "sent", "created_at": at.isoformat()})


A, B, C, D, E, F, G = (f"+9190000000{n:02d}" for n in range(1, 8))


def _mixed_db(sent_at=None):
    """A blocked + said stop; B said stop + said no; C said no + 3 unanswered; D 4 unanswered + over the week;
    E over the week only; F 2 unanswered (not enough); G nothing."""
    db = FakeSupabase()
    _lead(db, A, blocked_at="2026-11-01", opted_out=True)
    _lead(db, B, opted_out=True, broadcast_negative_reply_at="2026-11-12T08:00:00+00:00")
    _lead(db, C, broadcast_negative_reply_at="2026-11-18T08:00:00+00:00", outbound_no_reply_count=3)
    _lead(db, D, outbound_no_reply_count=4)
    _lead(db, E)
    _lead(db, F, outbound_no_reply_count=2)
    _lead(db, G)
    _lead(db, G, tenant=T2, blocked_at="2026-11-01", opted_out=True)   # another business: must not leak
    _sent_this_week(db, D, 2, sent_at)
    _sent_this_week(db, E, 2, sent_at)
    return db


def k(phone):
    return ra.phone_key(phone)


class SkipRuleTests(unittest.TestCase):
    def test_reason_order_blocked_then_stop_then_said_no_then_no_reply_then_weekly(self):
        out = ra.send_time_skips(_mixed_db(), T1, [A, B, C, D, E, F, G], now=NOW)
        self.assertEqual(out, {k(A): "blocked", k(B): "globally_opted_out", k(C): "said_no",
                               k(D): "no_reply", k(E): "weekly_limit"})

    def test_a_tag_opt_out_is_a_stop_reason(self):
        db = _mixed_db()
        with patch.object(ra, "_tag_opted_out_keys", return_value={k(G)}) as tag:
            out = ra.send_time_skips(db, T1, [G], tag_id="tag-1", now=NOW)
        self.assertEqual(out, {k(G): "tag_opted_out"})
        self.assertEqual(tag.call_args.args[3], "tag-1")

    def test_a_pick_overrides_only_the_reasons_it_names(self):
        db = _mixed_db()
        out = ra.send_time_skips(db, T1, [C], send_anyway={k(C): {"said_no"}}, now=NOW)
        self.assertEqual(out, {k(C): "no_reply"})            # C also isn't replying, and that wasn't picked
        out = ra.send_time_skips(db, T1, [C], send_anyway={k(C): {"said_no", "no_reply"}}, now=NOW)
        self.assertEqual(out, {})

    def test_a_pick_does_not_cover_a_stop_that_came_later(self):
        db = _mixed_db()
        next(r for r in db.rows("leads") if r["phone"] == C)["opted_out"] = True
        out = ra.send_time_skips(db, T1, [C], send_anyway={k(C): {"said_no", "no_reply"}}, now=NOW)
        self.assertEqual(out, {k(C): "globally_opted_out"})

    def test_blocked_is_never_picked(self):
        out = ra.send_time_skips(_mixed_db(), T1, [A],
                                 send_anyway={k(A): {"blocked", "said_stop", "said_no", "no_reply", "weekly_limit"}},
                                 now=NOW)
        self.assertEqual(out, {k(A): "blocked"})

    def test_the_lead_lookup_fails_closed(self):
        with patch.object(ra, "_lead_flags", side_effect=RuntimeError("db down")):
            with self.assertRaises(RuntimeError):
                ra.send_time_skips(_mixed_db(), T1, [G], now=NOW)

    def test_one_lookup_blip_is_retried_before_failing(self):
        db = _mixed_db()
        real = ra._lead_flags
        calls = []

        def flaky(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("db blip")
            return real(*a, **k)
        with patch.object(ra, "_lead_flags", side_effect=flaky), patch.object(ra.time, "sleep"):
            out = ra.send_time_skips(db, T1, [G], now=NOW)
        self.assertEqual(len(calls), 2)
        self.assertEqual(out, ra.send_time_skips(db, T1, [G], now=NOW))

    def test_the_tag_opt_out_lookup_fails_closed(self):
        db = _mixed_db()
        real_table = db.table

        def table(name):
            if name == "lead_tag_opt_outs":
                raise RuntimeError("db blip")
            return real_table(name)
        with patch.object(db, "table", side_effect=table):
            with self.assertRaises(RuntimeError):
                ra.send_time_skips(db, T1, [G], tag_id="t1", now=NOW)

    def test_the_weekly_lookup_still_fails_open(self):
        with patch.object(ra, "weekly_counts", side_effect=RuntimeError("db down")):
            out = ra.send_time_skips(_mixed_db(), T1, [E, B], now=NOW)
        self.assertEqual(out, {k(B): "globally_opted_out"})


class ClassifyTests(unittest.TestCase):
    def test_counts_by_first_reason_and_one_row_per_person_with_every_reason(self):
        people = [{"phone": p, "opted_in": True} for p in (A, B, C, D, E, F, G)]
        people.append({"phone": "+919000000099", "opted_in": False})
        out = ra.classify_people(_mixed_db(), T1, people, now=NOW)
        self.assertEqual({x: out[x] for x in ("no_opt_in", "blocked", "said_stop", "negative_reply", "no_reply",
                                              "over_cap", "will_get")},
                         {"no_opt_in": 1, "blocked": 1, "said_stop": 1, "negative_reply": 1, "no_reply": 1,
                          "over_cap": 1, "will_get": 2})
        rows = {r["phone"]: r for r in out["left_out_people"]}
        self.assertEqual(list(rows), [k(B), k(C), k(D), k(E)])   # first-reason order; blocked never listed
        self.assertEqual(rows[k(B)]["reasons"], {"said_stop": "all", "said_no": "2026-11-12T08:00:00+00:00"})
        self.assertEqual(rows[k(C)]["reasons"], {"said_no": "2026-11-18T08:00:00+00:00", "no_reply": 3})
        self.assertEqual(rows[k(D)]["reasons"], {"no_reply": 4, "weekly_limit": 2})
        self.assertEqual(rows[k(E)]["reasons"], {"weekly_limit": 2})
        self.assertEqual(rows[k(B)]["name"], "N02")
        self.assertNotIn("over_limit_people", out)


class GroupTests(unittest.TestCase):
    def test_reach_keeps_said_stop_members_as_people_other_callers_do_not(self):
        from app.routes import leads as leads_routes  # noqa: F401  (resolve_group imports from it)
        db = FakeSupabase()
        gid = str(uuid.uuid4())
        db.rows("customer_groups").append({"id": gid, "tenant_id": T1, "name": "G", "kind": "picked"})
        for name, phone, extra in (("ann", A, {}), ("bob", B, {"opted_out": True})):
            db.rows("leads").append({"id": name, "tenant_id": T1, "name": name, "phone": phone, "source": "whatsapp",
                                     "opt_in_source": "website", "created_at": "2026-01-01T00:00:00+00:00",
                                     "deleted_at": None, "opted_out": None, "whatsapp_undeliverable": None, **extra})
            db.rows("customer_group_members").append({"group_id": gid, "lead_id": name, "tenant_id": T1})
        ctx = {"tenant_id": T1, "role": "owner", "user_id": "u1", "permissions": []}
        plain = ra.resolve_group(db, ctx, gid)
        reach = ra.resolve_group(db, ctx, gid, include_stopped=True)
        self.assertEqual(([p["phone"] for p in plain["people"]], plain["members"]), ([A], 2))
        self.assertEqual((sorted(p["phone"] for p in reach["people"]), reach["members"], reach["stopped"]),
                         (sorted([A, B]), 2, 0))


class _Picker:
    def __init__(self, tenant_id, **_kw): pass
    def next(self): return {"id": "n1", "meta_phone_number_id": "pn1"}
    async def record_sent(self, sender): pass
    def numbers_used_label(self): return "+910000000000"


def run_scheduled(db, leads_json, tag_id=None):
    db.rows("message_templates").append({"tenant_id": T1, "name": "diwali", "status": "APPROVED",
                                         "language": "en", "body_text": "hi", "variations": []})
    db.rows("scheduled_broadcasts").append({"id": "sb1", "tenant_id": T1, "status": "pending",
                                            "template_name": "diwali", "leads_json": leads_json, "tag_id": tag_id,
                                            "variable_mapping": [], "opt_in_source": "website"})
    send = AsyncMock(return_value={"messages": [{"id": "w"}]})
    with patch.object(ex, "get_supabase", return_value=db), patch.object(ex, "SenderPicker", _Picker), \
            patch.object(ex, "send_template_message", new=send), patch.object(ex, "meter"), \
            patch.object(ex, "new_lead_score_and_segment", return_value=(10, "C")):
        result = asyncio.run(ex.execute_broadcast(dict(db.rows("scheduled_broadcasts")[-1])))
    sent = sorted(c.kwargs["to_number"] for c in send.call_args_list)
    rows = {r["phone"]: r for r in db.rows("broadcast_recipients") if r["broadcast_id"] == "sb1"}
    return result, sent, rows


def _live_db():
    """_mixed_db with this week's sends at the real clock: the runner reads the week from now."""
    return _mixed_db(datetime.now(timezone.utc) - timedelta(seconds=5))


class ScheduledRunTests(unittest.TestCase):
    def test_scheduled_run_skips_every_reason_with_its_label_and_none_as_failed(self):
        db = _live_db()
        with patch.object(ra, "_tag_opted_out_keys", return_value={k(G)}):
            result, sent, rows = run_scheduled(db, [{"phone": p, "name": "x"} for p in (A, B, C, D, E, F, G)],
                                               tag_id="tag-1")
        self.assertEqual(sent, [F])
        self.assertEqual({p: (r["send_status"], r.get("fail_reason")) for p, r in rows.items() if p != F},
                         {A: ("opted_out_skip", "blocked"), B: ("opted_out_skip", "globally_opted_out"),
                          C: ("opted_out_skip", "said_no"), D: ("opted_out_skip", "no_reply"),
                          E: ("opted_out_skip", "weekly_limit"), G: ("opted_out_skip", "tag_opted_out")})
        self.assertEqual((result["sent"], result["failed"], result["skipped_blocked"], result["opted_out_skipped"],
                          result["skipped_not_picked"], result["skipped_weekly_limit"]), (1, 0, 1, 2, 2, 1))
        entry = json.loads(next(r for r in db.rows("app_settings") if r["key"] == "broadcast_history")["value"])[0]
        self.assertEqual((entry["opted_out_skipped"], entry["skipped_not_picked"]), (2, 2))

    def test_scheduled_run_sends_people_picked_for_their_reasons(self):
        db = _live_db()
        result, sent, _ = run_scheduled(db, [
            {"phone": B, "send_anyway": ["said_stop", "said_no"]},
            {"phone": C, "send_anyway": ["said_no"]},                # still not replying: skipped
            {"phone": D, "send_anyway": ["no_reply", "weekly_limit"]},
            {"phone": E, "send_over_limit": True},                   # a row stored before this change
            {"phone": A, "send_anyway": ["said_stop"]}])             # blocked: never
        self.assertEqual(sent, sorted([B, D, E]))
        self.assertEqual((result["sent"], result["skipped_not_picked"], result["skipped_blocked"]), (3, 1, 1))


class HistoryTests(unittest.TestCase):
    def test_said_no_and_no_reply_skips_count_as_not_picked_not_failed(self):
        from app.routes import upload
        db = FakeSupabase()
        at = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        for phone, why in ((A, "said_no"), (B, "no_reply"), (C, "negative_reply_excluded")):
            db.rows("broadcast_recipients").append({"id": str(uuid.uuid4()), "tenant_id": T1, "broadcast_id": "h",
                                                    "phone": phone, "send_status": "opted_out_skip",
                                                    "fail_reason": why, "created_at": at})
        c = upload._classify_broadcast_outcomes(db, T1, "h", datetime.now(timezone.utc).isoformat())["counts"]
        self.assertEqual((c["skipped_not_picked"], c["failed"], c["opted_out"]), (2, 1, 0))   # old rows unchanged


if __name__ == "__main__":
    unittest.main()
