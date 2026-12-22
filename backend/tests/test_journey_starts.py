"""Journey starts from orders, payments, item asks, carts and birthdays
(docs/plans/journeys-more-starts.md, D4; migration 410)."""
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from app.services import journey_runs as jr
from app.services import journey_starts as js
from tests.fake_supabase import FakeSupabase

T, OTHER = "t1", "t2"
NOW = datetime(2026, 12, 21, 6, 30, tzinfo=timezone.utc)          # Monday 12:00 IST


@pytest.fixture
def db():
    return FakeSupabase()


@pytest.fixture(autouse=True)
def _clock():
    with patch.object(jr, "utcnow", return_value=NOW):
        yield


def journey(db, trigger, tenant=T, name=None, **kw):
    row = dict(tenant_id=tenant, name=name or trigger, trigger=trigger, trigger_filter={}, enabled=True, version=1,
               steps=[{"delay_minutes": 60, "message_type": "text", "message_content": "Hi"}],
               stop_on_reply=False, stop_on_booked=True, stop_on_ordered=False)
    row.update(kw)
    return db.add("journeys", **row)


def lead(db, tenant=T, **kw):
    return db.add("leads", **{"tenant_id": tenant, "name": "Asha", "phone": "919800000001", **kw})


def runs(db, trigger=None):
    ids = {j["id"] for j in db.rows("journeys") if trigger in (None, j["trigger"])}
    return [r for r in db.rows("journey_runs") if r["journey_id"] in ids]


def deal(db, who, **kw):
    return db.add("deals", **{"tenant_id": T, "lead_id": who["id"], "deal_number": 12, "order_code": "AST-0012",
                              "total_paise": 125000, "stage": "won", **kw})


# ── paid ─────────────────────────────────────────────────────────

def test_paid_order_starts_order_paid(db):
    journey(db, "order_paid")
    journey(db, "booking_paid")
    who = lead(db)
    d = deal(db, who)
    assert js.on_paid(db, T, d) == 1
    [r] = runs(db, "order_paid")
    assert r["ref_id"] == d["id"] and r["context"] == {"order_number": "AST-0012", "amount": "₹1,250"}
    assert runs(db, "booking_paid") == []


def test_paid_booking_advance_starts_booking_paid(db):
    journey(db, "order_paid")
    journey(db, "booking_paid", trigger_filter={"service_ids": ["s1"]})
    who = lead(db)
    d = deal(db, who)
    db.add("booking_services", id="s1", tenant_id=T, name="Facial")
    b = db.add("bookings", tenant_id=T, lead_id=who["id"], deal_id=d["id"], service_id="s1",
               start_at="2026-12-30T05:30:00+00:00", status="booked")
    assert js.on_paid(db, T, d) == 1
    [r] = runs(db, "booking_paid")
    assert r["ref_id"] == b["id"] and r["context"] == {"service": "Facial", "when": "Wed 30 Dec, 11:00 AM"}
    assert runs(db, "order_paid") == []


def test_mark_won_twice_starts_once(db):
    from app.services import deals
    journey(db, "order_paid")
    who = lead(db)
    d = deal(db, who, stage="awaiting_payment", paid_paise=125000)
    with patch.object(deals, "_deduct_for_deal", return_value=[]), \
         patch("app.services.properties.on_deal_paid"):
        assert deals.mark_won(T, d["id"], payment_method="cash", db=db)
        assert deals.mark_won(T, d["id"], payment_method="cash", db=db) is None
    assert len(runs(db, "order_paid")) == 1


def test_a_journey_error_never_breaks_the_action(db):
    from app.services import deals, orders
    who = lead(db)
    d = deal(db, who, stage="awaiting_payment", paid_paise=125000)
    with patch.object(jr, "start_for_event", side_effect=RuntimeError("boom")), \
         patch.object(deals, "_deduct_for_deal", return_value=[]), patch("app.services.properties.on_deal_paid"):
        assert deals.mark_won(T, d["id"], payment_method="cash", db=db)["deal"]["stage"] == "won"
    with patch.object(js, "_start", side_effect=RuntimeError("boom")):
        assert js.on_delivered(db, T, d) == 0


# ── delivered, date moved ────────────────────────────────────────

@pytest.mark.asyncio
async def test_delivered_starts_order_delivered(db):
    from app.services import orders
    journey(db, "order_delivered")
    who = lead(db)
    d = deal(db, who, delivery_status="ready", handover="pickup")
    with patch("app.services.auto_archive.archive_after_delivery"):
        await orders.move_delivery(db, T, d["id"], "delivered", tell_customer=False)
    [r] = runs(db, "order_delivered")
    assert r["ref_id"] == d["id"] and r["context"] == {"order_number": "AST-0012"}


def test_date_moved_later_starts_once_per_date(db):
    from app.services import orders
    journey(db, "order_date_moved")
    who = lead(db)
    d = deal(db, who, stage="awaiting_payment", ready_by="2026-12-24")
    with patch.object(orders, "_now", return_value=NOW):
        orders.change_ready_by(db, T, d["id"], "2026-12-30")
        orders.change_ready_by(db, T, d["id"], "2026-12-30")
        orders.change_ready_by(db, T, d["id"], "2027-01-02")
    keys = sorted(r["ref_key"] for r in runs(db, "order_date_moved"))
    assert keys == ["date:2026-12-30", "date:2027-01-02"]
    first = next(r for r in runs(db) if r["ref_key"] == "date:2026-12-30")
    assert first["context"] == {"order_number": "AST-0012", "new_date": "Wed 30 Dec"}
    assert db.rows("deals")[0]["ready_by"] == "2027-01-02"


def test_date_moved_earlier_or_first_set_starts_nothing(db):
    from app.services import orders
    journey(db, "order_date_moved")
    who = lead(db)
    no_date = deal(db, who, stage="awaiting_payment", ready_by=None)
    dated = deal(db, who, stage="awaiting_payment", ready_by="2026-12-30")
    with patch.object(orders, "_now", return_value=NOW):
        orders.change_ready_by(db, T, no_date["id"], "2026-12-28")
        orders.change_ready_by(db, T, dated["id"], "2026-12-26")
    assert runs(db) == []


@pytest.mark.parametrize("fields,value,words", [
    ({"stage": "lost"}, "2026-12-30", "cancelled"),
    ({"delivery_status": "delivered"}, "2026-12-30", "delivered"),
    ({"handover": "taken"}, "2026-12-30", "delivered"),
    ({}, "2026-12-20", "today or a later date"),
    ({}, "30/12/2026", "Pick a date"),
])
def test_change_ready_by_refuses_delivered_cancelled_and_past(db, fields, value, words):
    from app.services import orders
    d = deal(db, lead(db), **{"stage": "awaiting_payment", **fields})
    with patch.object(orders, "_now", return_value=NOW), pytest.raises(orders.OrderError, match=words):
        orders.change_ready_by(db, T, d["id"], value)


# ── item asks ────────────────────────────────────────────────────

def test_item_ask_starts_item_asked_once_a_day_and_leaves_interested_in_alone(db):
    journey(db, "item_asked")
    who = lead(db, interested_item_ids=["i0"])
    db.add("catalog_items", id="i1", tenant_id=T, name="Silk saree", price_paise=240000)
    assert js.on_item_asked(db, T, who["id"], "i1") == 1
    [r] = runs(db)
    assert r["ref_key"] == "item:i1:2026-12-21" and r["context"] == {"item": "Silk saree", "price": "₹2,400"}
    assert db.rows("leads")[0]["interested_item_ids"] == ["i0"]      # staff's list is theirs
    assert js.on_item_asked(db, T, who["id"], "i1") == 0            # same item, same day: once
    db.table("journey_runs").update({"status": "finished"}).eq("id", r["id"]).execute()
    with patch.object(jr, "utcnow", return_value=NOW + timedelta(days=30)):
        assert js.on_item_asked(db, T, who["id"], "i1") == 1        # asked again a month later


def test_item_from_another_business_starts_nothing(db):
    journey(db, "item_asked")
    who = lead(db)
    db.add("catalog_items", id="i9", tenant_id=OTHER, name="Theirs", price_paise=100)
    assert js.on_item_asked(db, T, who["id"], "i9") == 0
    assert runs(db) == [] and not db.rows("leads")[0].get("interested_item_ids")


def test_staff_interest_starts_only_new_items(db):
    from app.services import interested_in
    journey(db, "item_asked")
    who = lead(db, interested_item_ids=["i1"])
    for i in ("i1", "i2"):
        db.add("catalog_items", id=i, tenant_id=T, name=i, price_paise=100)
    with patch.object(js, "on_item_asked", return_value=1) as asked:
        interested_in.set_items(db, T, who["id"], ["i1", "i2"])
    asked.assert_called_once_with(db, T, who["id"], "i2")


# ── carts ────────────────────────────────────────────────────────

def cart(db, who, hours_ago, lines=({"item_id": "i1", "qty": 2},)):
    return db.add("shop_carts", tenant_id=who["tenant_id"], lead_id=who["id"], lines=list(lines),
                  updated_at=(NOW - timedelta(hours=hours_ago)).isoformat())


def test_cart_left_an_hour_starts_once(db):
    journey(db, "cart_left")
    who = lead(db)
    c = cart(db, who, hours_ago=2)
    with patch.object(js, "_cart_link", return_value="https://x/shop/tok"):
        assert js.scan_carts(db, NOW) == 1
        assert js.scan_carts(db, NOW) == 0
    [r] = runs(db)
    assert r["ref_key"] == f"cart:{c['updated_at']}" and r["context"] == {"cart_link": "https://x/shop/tok", "items": "2"}


@pytest.mark.parametrize("hours_ago,lines", [(0.5, [{"item_id": "i1", "qty": 1}]), (5, [{"item_id": "i1", "qty": 1}]),
                                              (2, [])])
def test_fresh_old_or_empty_cart_starts_nothing(db, hours_ago, lines):
    journey(db, "cart_left")
    cart(db, lead(db), hours_ago=hours_ago, lines=lines)
    assert js.scan_carts(db, NOW) == 0


def test_cart_with_a_later_order_starts_nothing(db):
    journey(db, "cart_left")
    who = lead(db)
    cart(db, who, hours_ago=3)
    deal(db, who, created_at=(NOW - timedelta(hours=2)).isoformat())
    assert js.scan_carts(db, NOW) == 0


def test_no_cart_journey_reads_no_carts(db):
    cart(db, lead(db), hours_ago=2)
    journey(db, "cart_left", tenant=OTHER)
    assert js.scan_carts(db, NOW) == 0


# ── birthdays ────────────────────────────────────────────────────

def ist(day: date, hour: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=js.IST).astimezone(timezone.utc)


def test_birthday_starts_after_10_ist_once_a_year(db):
    journey(db, "birthday")
    who = lead(db, birthday="1990-12-21", birthday_mmdd=1221)
    lead(db, birthday="1990-12-22", birthday_mmdd=1222)
    lead(db, tenant=OTHER, birthday="1990-12-21", birthday_mmdd=1221)
    assert js.scan_birthdays(db, ist(date(2026, 12, 21), 9)) == 0
    assert js.scan_birthdays(db, ist(date(2026, 12, 21), 10)) == 1
    assert js.scan_birthdays(db, ist(date(2026, 12, 21), 15)) == 0
    [r] = runs(db)
    assert r["lead_id"] == who["id"] and r["ref_key"] == "birthday:2026"


def test_feb_29_birthday_starts_on_feb_28(db):
    journey(db, "birthday")
    lead(db, birthday="2000-02-29", birthday_mmdd=229)
    assert js.scan_birthdays(db, ist(date(2027, 2, 28), 11)) == 1
    assert js.scan_birthdays(db, ist(date(2028, 2, 28), 11)) == 0   # a leap year: it waits for the 29th
    assert js.scan_birthdays(db, ist(date(2028, 2, 29), 11)) == 1


def test_scans_never_raise():
    broken = MagicMock()
    broken.table.side_effect = RuntimeError("db down")
    assert js.scan_carts(broken, NOW) == 0 and js.scan_birthdays(broken, NOW) == 0


def test_items_the_ai_shows_count_only_when_the_customer_asked(db):
    db.add("catalog_items", id="i1", tenant_id=T, name="Silk Saree", price_paise=100)
    db.add("catalog_items", id="i2", tenant_id=T, name="Cotton Kurti", price_paise=100)
    with patch.object(js, "on_item_asked", return_value=1) as asked:
        assert js.on_items_shown(db, T, "l1", ["i1", "i1", "i2"], "Do you have sarees?") == 1   # named
        assert js.on_items_shown(db, T, "l1", ["i1", "i2"], "hi, good morning") == 0          # AI's own pick
        assert js.on_items_shown(db, T, "l1", ["i2"], "intha dress evlo?") == 1               # price asked
        assert js.on_items_shown(db, T, "l1", ["i2"], "இதன் விலை என்ன") == 1                  # price, in Tamil
    assert [c.args[3] for c in asked.call_args_list] == ["i1", "i2", "i2"]
    assert js.on_items_shown(db, T, "l1", None, "sarees") == 0
    with patch.object(js, "on_item_asked", side_effect=RuntimeError("boom")):
        assert js.on_items_shown(db, T, "l1", ["i1"], "saree") == 0


def test_change_date_route_saves_and_explains_a_refusal(db):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.routes import orders as routes
    app = FastAPI()
    app.include_router(routes.router, prefix="/api/v1/orders")
    app.dependency_overrides[routes.require_deals_manage] = lambda: {"tenant_id": T, "user_id": "u1"}
    d = deal(db, lead(db), stage="awaiting_payment", ready_by="2026-12-24")
    with patch.object(routes, "get_supabase", return_value=db), patch("app.services.orders._now", return_value=NOW):
        client = TestClient(app)
        ok = client.post(f"/api/v1/orders/{d['id']}/ready-by", json={"ready_by": "2026-12-30"})
        past = client.post(f"/api/v1/orders/{d['id']}/ready-by", json={"ready_by": "2026-12-01"})
    assert ok.status_code == 200 and ok.json() == {"ready_by": "2026-12-30"}
    assert past.status_code == 400 and "today or a later date" in past.json()["detail"]


def test_booking_came_carries_the_service_name(db):
    journey(db, "booking_came")
    who = lead(db)
    db.add("booking_services", id="s1", tenant_id=T, name="Facial")
    b = db.add("bookings", tenant_id=T, lead_id=who["id"], service_id="s1", start_at="2026-12-21T05:30:00+00:00")
    assert js.on_booking(db, T, b, "booking_came") == 1
    [r] = runs(db)
    assert r["ref_id"] == b["id"] and r["context"] == {"service": "Facial"}


# ── review fixes ─────────────────────────────────────────────────

def test_scans_skip_deleted_customers(db):
    journey(db, "birthday")
    journey(db, "cart_left")
    gone = lead(db, birthday="1990-12-21", birthday_mmdd=1221, deleted_at="2026-12-01T00:00:00+00:00")
    cart(db, gone, hours_ago=2)
    assert js.scan_birthdays(db, ist(date(2026, 12, 21), 11)) == 0
    assert js.scan_carts(db, NOW) == 0


def test_scans_look_up_runs_in_small_batches(db):
    journey(db, "birthday")
    for _ in range(250):
        lead(db, birthday="1990-12-21", birthday_mmdd=1221)
    sizes = []
    real = js._started_keys
    def spy(db_, journey_ids, lead_ids):
        sizes.append(len(lead_ids))
        return real(db_, journey_ids, lead_ids)
    with patch.object(js, "_started_keys", side_effect=spy):
        assert js.scan_birthdays(db, ist(date(2026, 12, 21), 11)) == 250
    assert max(sizes) <= 100           # a long in_() list goes in the URL


def test_ai_item_asks_never_touch_interested_in(db):
    journey(db, "item_asked")
    have = [f"old{i}" for i in range(10)]
    who = lead(db, interested_item_ids=have)
    db.add("catalog_items", id="new", tenant_id=T, name="New saree", price_paise=100)
    js.on_items_shown(db, T, who["id"], ["new"], "saree price?")
    assert db.rows("leads")[0]["interested_item_ids"] == have


def test_a_partly_paid_booking_advance_starts_booking_paid_once(db):
    from app.services import deals
    journey(db, "booking_paid")
    who = lead(db)
    d = deal(db, who, stage="quoted", total_paise=200000, paid_paise=0)
    db.add("booking_services", id="s1", tenant_id=T, name="Facial")
    b = db.add("bookings", tenant_id=T, lead_id=who["id"], deal_id=d["id"], service_id="s1",
               start_at="2026-12-30T05:30:00+00:00", status="booked")
    with patch.object(deals, "_insert_payment", return_value=True), patch.object(deals, "_payment_seen", return_value=False):
        out = deals.record_payment(T, d["id"], 50000, "cash", db=db)
    assert out["status"] == "recorded" and out["won"] is False
    [r] = runs(db)
    assert r["ref_id"] == b["id"]
    assert js.on_paid(db, T, {**d, "stage": "won"}) == 0                 # paying the rest starts nothing new


def test_a_partly_paid_order_starts_nothing(db):
    from app.services import deals
    journey(db, "order_paid")
    d = deal(db, lead(db), stage="awaiting_payment", total_paise=200000, paid_paise=0)
    with patch.object(deals, "_insert_payment", return_value=True), patch.object(deals, "_payment_seen", return_value=False):
        deals.record_payment(T, d["id"], 50000, "cash", db=db)
    assert runs(db) == []


# ── second review fixes ──────────────────────────────────────────

def test_a_changed_cart_starts_no_second_run_while_one_runs(db):
    journey(db, "cart_left")
    who = lead(db)
    c = cart(db, who, hours_ago=2)
    with patch.object(js, "_cart_link", return_value="https://x/shop/tok"):
        assert js.scan_carts(db, NOW) == 1
        db.table("shop_carts").update({"updated_at": (NOW - timedelta(hours=1.5)).isoformat()}).eq("lead_id", c["lead_id"]).execute()
        assert js.scan_carts(db, NOW) == 0
    assert len(runs(db)) == 1


def test_cart_scan_reads_every_cart_past_the_row_cap(db):
    journey(db, "cart_left")
    db.max_rows = 100
    for _ in range(150):
        cart(db, lead(db), hours_ago=2)
    with patch.object(js, "_cart_link", return_value="https://x/shop/tok"):
        assert js.scan_carts(db, NOW) == 150


def test_moving_the_date_again_replaces_the_earlier_run(db):
    journey(db, "order_date_moved")
    d = deal(db, lead(db), stage="awaiting_payment")
    assert js.on_date_moved(db, T, d, date(2026, 12, 28)) == 1
    assert js.on_date_moved(db, T, d, date(2026, 12, 31)) == 1
    old, new = sorted(runs(db), key=lambda r: r["ref_key"])
    assert old["status"] == "stopped" and old["stop_reason"] == "replaced"
    assert new["status"] == "running" and new["context"]["new_date"] == "Thu 31 Dec"


def _booking(db, who, d, start_at, status="booked"):
    db.add("booking_services", id="s1", tenant_id=T, name="Facial")
    return db.add("bookings", tenant_id=T, lead_id=who["id"], deal_id=d["id"], service_id="s1",
                  start_at=start_at, status=status)


def test_paying_at_the_visit_is_no_advance(db):
    journey(db, "booking_paid")
    journey(db, "order_paid")
    who = lead(db)
    d = deal(db, who, stage="awaiting_payment", paid_paise=0)
    _booking(db, who, d, (NOW - timedelta(hours=1)).isoformat(), status="came")
    assert js.on_part_paid(db, T, d) == 0
    assert js.on_paid(db, T, d) == 0                     # a booking's own order: never "an order is paid"
    assert runs(db) == []


def test_an_advance_before_the_visit_still_starts(db):
    journey(db, "booking_paid")
    who = lead(db)
    d = deal(db, who, stage="awaiting_payment", paid_paise=0)
    _booking(db, who, d, (NOW + timedelta(days=2)).isoformat())
    assert js.on_part_paid(db, T, d) == 1


def test_moving_back_to_an_earlier_date_keeps_the_running_run(db):
    journey(db, "order_date_moved")
    d = deal(db, lead(db), stage="awaiting_payment")
    js.on_date_moved(db, T, d, date(2026, 12, 31))
    js.on_date_moved(db, T, d, date(2027, 1, 2))
    assert js.on_date_moved(db, T, d, date(2026, 12, 31)) == 0      # that date already had its run
    assert [r["ref_key"] for r in runs(db) if r["status"] == "running"] == ["date:2027-01-02"]


def test_cart_scan_reads_only_real_cart_columns(db):
    """The fake database takes any column; the real shop_carts (migration 364) has no id."""
    import pathlib
    import re
    sql = (pathlib.Path(__file__).parents[1] / "supabase/migrations/364_whatsapp_shop.sql").read_text(encoding="utf-8")
    block = sql.split("CREATE TABLE IF NOT EXISTS shop_carts (")[1].split(");")[0]
    real = {m.group(1) for m in re.finditer(r"^\s*([a-z_]+)\s+[a-z]", block, re.M)} - {"primary"}
    journey(db, "cart_left")
    asked: list[str] = []
    real_table = db.table
    def spy(name):
        q = real_table(name)
        if name == "shop_carts":
            orig = q.select
            q.select = lambda cols, *a, **k: (asked.append(cols), orig(cols, *a, **k))[1]
        return q
    with patch.object(db, "table", side_effect=spy):
        js.scan_carts(db, NOW)
    assert asked and all({c.strip() for c in cols.split(",")} <= real for cols in asked), (asked, real)


# ── the next visit is tomorrow (migration 417) ───────────────────

def came(db, who, **kw):
    """Came last week, the next visit is Tue 22 Dec (the clock is Mon 21 Dec, 12:00 IST)."""
    return db.add("bookings", **{"tenant_id": T, "lead_id": who["id"], "phone": who["phone"], "service_id": "s1",
                                 "status": "came", "came_at": "2026-12-14T06:00:00+00:00",
                                 "start_at": "2026-12-14T05:30:00+00:00", "next_visit_on": "2026-12-22", **kw})


def upcoming(db, **kw):
    return db.add("bookings", **{"tenant_id": T, "lead_id": None, "phone": "+910000000000", "status": "booked",
                                 "start_at": "2026-12-28T05:30:00+00:00", **kw})


def test_next_visit_starts_once_the_day_before_from_10_am(db):
    journey(db, "next_visit_due")
    db.add("booking_services", id="s1", tenant_id=T, name="Facial")
    who = lead(db)
    b = came(db, who)
    came(db, lead(db, phone="919800000002"), next_visit_on="2026-12-23")
    came(db, lead(db, phone="919800000003"), next_visit_on=None)
    came(db, lead(db, phone="919800000004"), status="no_show")
    came(db, lead(db, tenant=OTHER), tenant_id=OTHER)
    assert js.scan_next_visits(db, ist(date(2026, 12, 21), 9)) == 0
    assert js.scan_next_visits(db, ist(date(2026, 12, 21), 10)) == 1
    assert js.scan_next_visits(db, ist(date(2026, 12, 21), 15)) == 0
    [r] = runs(db)
    assert r["lead_id"] == who["id"] and r["ref_id"] == b["id"] and r["ref_key"] == "next:2026-12-22"
    assert r["context"] == {"service": "Facial", "next_date": "Tue 22 Dec"}


def test_next_visit_runs_in_the_every_10_minutes_job(db):
    journey(db, "next_visit_due")
    came(db, lead(db))
    assert js.run_scans(db, ist(date(2026, 12, 21), 11)) == 1


def test_next_visit_skips_someone_marked_came_today(db):
    journey(db, "next_visit_due")
    came(db, lead(db), came_at="2026-12-20T18:45:00+00:00")          # 12:15 AM today, India time
    assert js.scan_next_visits(db, NOW) == 0


@pytest.mark.parametrize("by", ["lead", "phone"])
def test_next_visit_skips_someone_with_a_booking_coming_up(db, by):
    journey(db, "next_visit_due")
    who = lead(db)
    came(db, who)
    b = upcoming(db, **({"lead_id": who["id"]} if by == "lead" else {"phone": who["phone"]}))
    for status in ("booked", "held"):
        db.rows("bookings")[1]["status"] = status
        assert js.scan_next_visits(db, NOW) == 0
    db.rows("bookings")[1]["status"] = "cancelled"
    assert b and js.scan_next_visits(db, NOW) == 1


@pytest.mark.parametrize("service,start,goes", [
    ("s2", "2027-02-28T05:30:00+00:00", 1),        # a haircut in February says nothing about tomorrow's facial
    ("s2", "2026-12-22T05:30:00+00:00", 0),        # they are coming tomorrow anyway, and that booking reminds them
    ("s1", "2027-02-28T05:30:00+00:00", 0),        # the same service, booked for another day instead
])
def test_only_a_booking_that_replaces_the_next_visit_is_in_the_way(db, service, start, goes):
    journey(db, "next_visit_due")
    who = lead(db)
    came(db, who)
    upcoming(db, lead_id=who["id"], phone=who["phone"], service_id=service, start_at=start)
    assert js.scan_next_visits(db, NOW) == goes


@pytest.mark.parametrize("service,saved,started", [
    ("s1", None, 0),              # told "22 Dec", came early on the 14th: nothing to remind about
    ("s1", "2026-12-22", 1),      # the same date said again on the 14th: one reminder, not two
    ("s2", None, 1),              # came for something else: the first next visit stands
])
def test_next_visit_when_they_came_again_since(db, service, saved, started):
    journey(db, "next_visit_due")
    who = lead(db)
    came(db, who, came_at="2026-12-07T06:00:00+00:00", start_at="2026-12-07T05:30:00+00:00")
    came(db, who, service_id=service, next_visit_on=saved)
    assert js.scan_next_visits(db, NOW) == started


def test_a_past_booking_or_another_customers_is_not_in_the_way(db):
    journey(db, "next_visit_due")
    who = lead(db)
    came(db, who)
    upcoming(db, lead_id=who["id"], start_at="2026-12-20T05:30:00+00:00")
    upcoming(db)
    upcoming(db, tenant_id=OTHER, lead_id=who["id"], phone=who["phone"])
    assert js.scan_next_visits(db, NOW) == 1


def test_next_visit_keeps_to_the_journeys_services_and_leaves_deleted_customers_out(db):
    journey(db, "next_visit_due", trigger_filter={"service_ids": ["s2"]})
    came(db, lead(db))
    came(db, lead(db, phone="919800000002", deleted_at="2026-12-01T00:00:00+00:00"), service_id="s2")
    assert js.scan_next_visits(db, NOW) == 0
    came(db, lead(db, phone="919800000003"), service_id="s2")
    assert js.scan_next_visits(db, NOW) == 1


def test_next_visit_reads_every_page(db):
    journey(db, "next_visit_due")
    for i in range(230):
        came(db, lead(db, phone=f"9198{i:08d}"))
    assert js.scan_next_visits(db, NOW) == 230


def test_next_visit_scan_never_raises():
    broken = MagicMock()
    broken.table.side_effect = RuntimeError("column next_visit_on does not exist")
    assert js.scan_next_visits(broken, NOW) == 0
