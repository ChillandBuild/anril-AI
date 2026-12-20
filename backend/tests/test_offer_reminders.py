""""Offer ending soon" journey starts (docs/plans/offers.md D7): a sale item in the cart, asked about a sale
item, or got a code and didn't use it, inside the journey's hours before the end."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.services import coupons, journey_runs as jr, journey_starts as js, journeys
from tests.fake_supabase import FakeSupabase
from tests.test_journey_starts import journey, lead, runs

T = "t1"
NOW = datetime(2026, 12, 21, 6, 30, tzinfo=timezone.utc)          # Monday 12:00 IST


@pytest.fixture
def db():
    d = FakeSupabase()
    d.add("catalog_items", id="saree", tenant_id=T, name="Silk saree", price_paise=100000)
    d.add("catalog_items", id="kurti", tenant_id=T, name="Cotton kurti", price_paise=50000)
    return d


@pytest.fixture(autouse=True)
def _clock():
    with patch.object(jr, "utcnow", return_value=NOW), patch.object(coupons, "utcnow", return_value=NOW):
        yield


def sale(db, ends_in=timedelta(hours=10), items=("saree",), **kw):
    return db.add("sales", **{"tenant_id": T, "name": "Diwali", "pct": 20, "item_ids": list(items), "enabled": True,
                              "starts_at": (NOW - timedelta(days=2)).isoformat(),
                              "ends_at": (NOW + ends_in).isoformat(), **kw})


def code(db, ends_in=timedelta(hours=10)):
    return db.add("coupons", **{"tenant_id": T, "code": "DIWALI10", "kind": "pct", "value": 10, "enabled": True,
                                "once_per_customer": True, "starts_at": (NOW - timedelta(days=2)).isoformat(),
                                "ends_at": (NOW + ends_in).isoformat()})


def cart(db, who, item="saree", hours_ago=30):
    db.rows("shop_carts").append({"tenant_id": T, "lead_id": who["id"], "lines": [{"item_id": item, "qty": 1}],
                                  "updated_at": (NOW - timedelta(hours=hours_ago)).isoformat()})


# ── a sale item in the cart ──────────────────────────────────────

def test_cart_with_a_sale_item_starts_once_inside_the_hours(db):
    journey(db, "sale_ending_cart", trigger_filter={"hours_before": 24})
    s = sale(db)
    who = lead(db)
    cart(db, who)
    assert js.scan_offer_endings(db, NOW) == 1
    [r] = runs(db, "sale_ending_cart")
    assert r["ref_id"] == s["id"] and r["lead_id"] == who["id"]
    assert r["context"]["item"] == "Silk saree" and r["context"]["sale_price"] == "₹800"
    assert r["context"]["ends"] == "Mon 21 Dec" and r["context"]["cart_link"].startswith("http")
    assert js.scan_offer_endings(db, NOW) == 0                     # once per sale


def test_too_early_or_not_a_sale_item_starts_nothing(db):
    journey(db, "sale_ending_cart", trigger_filter={"hours_before": 6})
    sale(db, ends_in=timedelta(hours=10))                          # 10 h left, the journey says 6
    cart(db, lead(db))
    cart(db, lead(db, phone="9198"), item="kurti")
    assert js.scan_offer_endings(db, NOW) == 0


def test_ended_sale_or_deleted_customer_starts_nothing(db):
    journey(db, "sale_ending_cart")
    sale(db, ends_in=timedelta(hours=-1))
    cart(db, lead(db))
    sale(db, items=("kurti",))
    cart(db, lead(db, phone="9198", deleted_at="2026-12-01"), item="kurti")
    assert js.scan_offer_endings(db, NOW) == 0


def test_two_journeys_with_their_own_hours(db):
    early = journey(db, "sale_ending_cart", name="A day before", trigger_filter={"hours_before": 24})
    journey(db, "sale_ending_cart", name="Last hours", trigger_filter={"hours_before": 3})
    sale(db, ends_in=timedelta(hours=10))
    cart(db, lead(db))
    assert js.scan_offer_endings(db, NOW) == 1
    assert [r["journey_id"] for r in runs(db, "sale_ending_cart")] == [early["id"]]


# ── asked about a sale item ──────────────────────────────────────

def test_asked_about_a_sale_item_in_the_last_30_days(db):
    journey(db, "sale_ending_asked")
    sale(db)
    a, b = lead(db), lead(db, phone="9198")
    db.add("item_asks", tenant_id=T, lead_id=a["id"], item_id="saree", asked_at=(NOW - timedelta(days=3)).isoformat())
    db.add("item_asks", tenant_id=T, lead_id=b["id"], item_id="saree", asked_at=(NOW - timedelta(days=40)).isoformat())
    assert js.scan_offer_endings(db, NOW) == 1
    assert [r["lead_id"] for r in runs(db, "sale_ending_asked")] == [a["id"]]


def test_ordered_since_asking_starts_nothing(db):
    journey(db, "sale_ending_asked")
    sale(db)
    a = lead(db)
    db.add("item_asks", tenant_id=T, lead_id=a["id"], item_id="saree", asked_at=(NOW - timedelta(days=3)).isoformat())
    db.add("deals", tenant_id=T, lead_id=a["id"], stage="won", created_at=(NOW - timedelta(days=1)).isoformat())
    assert js.scan_offer_endings(db, NOW) == 0


def test_an_item_ask_is_remembered_even_without_an_item_journey(db):
    who = lead(db)
    js.on_item_asked(db, T, who["id"], "saree")
    js.on_item_asked(db, T, who["id"], "saree")
    [row] = db.rows("item_asks")
    assert (row["lead_id"], row["item_id"]) == (who["id"], "saree")


# ── got the code, didn't use it ──────────────────────────────────

def test_got_the_code_and_did_not_use_it(db):
    journey(db, "coupon_unused")
    c = code(db)
    a, b = lead(db), lead(db, phone="9198")
    for who in (a, b):
        db.add("coupon_sends", tenant_id=T, coupon_id=c["id"], lead_id=who["id"], broadcast_id="b1")
    db.add("coupon_uses", tenant_id=T, coupon_id=c["id"], lead_id=b["id"], deal_id="d1", discount_paise=100,
           once_key=b["id"])
    assert js.scan_offer_endings(db, NOW) == 1
    [r] = runs(db, "coupon_unused")
    assert r["lead_id"] == a["id"] and r["ref_id"] == c["id"]
    assert r["context"]["code"] == "DIWALI10" and "?code=DIWALI10" in r["context"]["offer_link"]


def test_later_scans_make_no_new_shop_links_for_people_already_started(db):
    journey(db, "sale_ending_cart")
    journey(db, "coupon_unused")
    sale(db)
    c = code(db)
    who = lead(db)
    cart(db, who)
    db.add("coupon_sends", tenant_id=T, coupon_id=c["id"], lead_id=who["id"], broadcast_id="b1")
    assert js.scan_offer_endings(db, NOW) == 2
    from app.services import shop_links
    with patch.object(shop_links, "issue_token", return_value="tok") as issue:   # the scans swallow errors
        assert js.scan_offer_endings(db, NOW) == 0
    assert issue.call_count == 0


# ── the run stops when the offer is over ─────────────────────────

def test_a_run_stops_once_the_sale_ends_or_the_code_is_used(db):
    j = journey(db, "sale_ending_cart")
    s = sale(db, ends_in=timedelta(hours=-1))
    who = lead(db)
    run = {"tenant_id": T, "lead_id": who["id"], "ref_id": s["id"], "started_at": NOW.isoformat()}
    step = {"message_type": "text"}
    assert jr.check(db, T, run, j, who, step, NOW, {})[:2] == ("stop", "offer_ended")
    cj = journey(db, "coupon_unused")
    c = code(db)
    crun = {**run, "ref_id": c["id"]}
    db.add("coupon_uses", tenant_id=T, coupon_id=c["id"], lead_id=who["id"], deal_id="d1", discount_paise=1,
           once_key=who["id"])
    assert jr.check(db, T, crun, cj, who, step, NOW, {})[:2] == ("stop", "offer_used")


# ── the journey editor's rules ───────────────────────────────────

def test_hours_before_only_for_offer_starts_and_in_range(db):
    steps = [{"delay_minutes": 0, "message_type": "call", "note": "Remind them"}]
    out = journeys.validate(db, T, {"name": "x", "trigger": "coupon_unused", "trigger_filter": {"hours_before": 12},
                                    "steps": steps})
    assert out["trigger_filter"] == {"hours_before": 12} and out["stop_on_ordered"] is True
    with pytest.raises(journeys.JourneyError, match="Pick 1 to 168 hours before the end"):
        journeys.validate(db, T, {"name": "x", "trigger": "coupon_unused", "trigger_filter": {"hours_before": 200},
                                  "steps": steps})
    with pytest.raises(journeys.JourneyError, match="Hours before the end are only for offer starts"):
        journeys.validate(db, T, {"name": "x", "trigger": "cart_left", "trigger_filter": {"hours_before": 5},
                                  "steps": steps})


def test_offer_steps_must_all_go_out_before_the_end(db):
    """Waits add up from the start; a step due at or after the end never sends (the run stops "offer_ended")."""
    call = {"message_type": "call", "note": "Remind them"}
    body = lambda *waits: {"name": "x", "trigger": "sale_ending_cart", "trigger_filter": {"hours_before": 24},
                           "steps": [{**call, "delay_minutes": w} for w in waits]}
    assert len(journeys.validate(db, T, body(0, 23 * 60))["steps"]) == 2
    with pytest.raises(journeys.JourneyError, match="Step 1: it would go out after the offer ends"):
        journeys.validate(db, T, body(24 * 60))
    with pytest.raises(journeys.JourneyError, match="Step 2: it would go out after the offer ends"):
        journeys.validate(db, T, body(12 * 60, 12 * 60))
    # Other starts have no end, so any wait is fine.
    assert journeys.validate(db, T, {**body(3 * 24 * 60), "trigger": "cart_left", "trigger_filter": {}})


# ── late joiners: a step that can't go out before the end stops the run at once, saying why ─────

def test_a_late_joiner_whose_first_step_comes_after_the_end_stops_at_once(db):
    j = journey(db, "sale_ending_cart", trigger_filter={"hours_before": 24})          # step 1 waits 60 minutes
    s = sale(db, ends_in=timedelta(minutes=30))
    who = lead(db)
    jr.start_for_event(db, T, who["id"], "sale_ending_cart", s["id"], ref_key=f"sale:{s['id']}")
    (run,) = runs(db, "sale_ending_cart")
    assert (run["status"], run["stop_reason"]) == ("stopped", "too_late")
    assert jr.words("too_late") == "Joined too late: the sale or code ends before this step"
    # The same start with time to spare runs as usual.
    s2 = sale(db, ends_in=timedelta(hours=5))
    jr.start_for_event(db, T, who["id"], "sale_ending_cart", s2["id"], ref_key=f"sale:{s2['id']}")
    assert [r["status"] for r in runs(db, "sale_ending_cart")] == ["stopped", "running"]


def test_the_next_step_that_falls_after_the_end_stops_the_run(db):
    c = code(db, ends_in=timedelta(hours=2))
    run = db.add("journey_runs", tenant_id=T, journey_id="j1", lead_id="L1", ref_id=c["id"], ref_key=f"coupon:{c['id']}",
                 steps=[{"delay_minutes": 0}, {"delay_minutes": 180}], next_index=0, status="running")
    jr._move_on(db, run, 0, NOW)
    assert (db.rows("journey_runs")[0]["status"], db.rows("journey_runs")[0]["stop_reason"]) == ("stopped", "too_late")


def test_a_hold_that_ends_after_the_offer_stops_instead_of_waiting(db):
    j = journey(db, "sale_ending_cart")
    s = sale(db, ends_in=timedelta(minutes=30))
    who = lead(db)
    run = {"tenant_id": T, "lead_id": who["id"], "ref_id": s["id"], "ref_key": f"sale:{s['id']}",
           "started_at": NOW.isoformat(), "next_at": NOW.isoformat()}
    closed = {"on": True, "start": "13:00", "end": "21:00", "days": list(range(7))}   # opens 13:00 IST, NOW is 12:00
    with patch.object(jr, "ai_replies_allowed", return_value=True), patch.object(jr.lr, "_team_has_it", return_value=None), \
            patch.object(jr.daily_limit, "automatic_sent_today", return_value=0):
        assert jr.check(db, T, run, j, who, {"message_type": "text"}, NOW, closed)[:2] == ("stop", "too_late")
        later = sale(db, ends_in=timedelta(hours=5))
        assert jr.check(db, T, {**run, "ref_id": later["id"], "ref_key": f"sale:{later['id']}"}, j, who,
                        {"message_type": "text"}, NOW, closed)[:2] == ("wait", "hours")
