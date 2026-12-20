"""A coupon picked in a broadcast fills the "Coupon code" and "Offer link" blanks per person, and Anril
records who got it, only for real sends (docs/plans/offers.md D6)."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from app.services import broadcast_executor, coupons, shop_links
from tests.fake_supabase import FakeSupabase
from tests.test_broadcast_executor_resume import LEAD_A, LEAD_B, ROW, FakeDB, _FixedPicker, _templates

T = "tenant-1"
NOW = datetime.now(timezone.utc)


@pytest.fixture
def db():
    d = FakeSupabase()
    d.add("leads", id="L1", tenant_id=T, name="Ann", phone="+911", deleted_at=None)
    return d


def make(db, **kw):
    return coupons.save_coupon(db, T, {"code": "DIWALI10", "kind": "pct", "value": 10,
                                       "starts_at": (NOW - timedelta(days=1)).isoformat(),
                                       "ends_at": (NOW + timedelta(days=2)).isoformat(), **kw}, "u1")


def test_offer_link_opens_the_shop_with_the_code(monkeypatch):
    monkeypatch.setenv("FRONTEND_URL", "https://shop.example")
    assert shop_links.shop_url("tok", code="DIWALI10") == "https://shop.example/shop/tok?code=DIWALI10"
    assert shop_links.shop_url("tok") == "https://shop.example/shop/tok"


def test_only_a_live_code_of_this_business_can_go_in_a_broadcast(db):
    c = make(db)
    assert coupons.for_broadcast(db, T, c["id"])["code"] == "DIWALI10"
    with pytest.raises(coupons.CouponError, match="Pick one of your codes"):
        coupons.for_broadcast(db, "tenant-2", c["id"])
    ended = make(db, code="OLD", starts_at=(NOW - timedelta(days=3)).isoformat(),
                 ends_at=(NOW - timedelta(days=1)).isoformat())
    with pytest.raises(coupons.CouponError, match="OLD has ended. Pick a code that's still on"):
        coupons.for_broadcast(db, T, ended["id"])


def test_values_fill_the_code_and_the_persons_own_offer_link_only_when_asked(db, monkeypatch):
    monkeypatch.setenv("FRONTEND_URL", "https://shop.example")
    c = make(db)
    plain = coupons.broadcast_values(db, T, c, "L1", ["name", "@coupon_code"])
    assert plain == {"@coupon_code": "DIWALI10"} and db.rows("shop_links") == []
    linked = coupons.broadcast_values(db, T, c, "L1", ["@coupon_code", "@offer_link"])
    token = db.rows("shop_links")[0]["token"]
    assert linked["@offer_link"] == f"https://shop.example/shop/{token}?code=DIWALI10"


def test_no_offer_link_message_goes_to_a_number_with_no_customer_record(db):
    # Else the blank would fall back to the word "Customer" where the link should be.
    c = make(db)
    assert coupons.broadcast_values(db, T, c, None, ["@coupon_code"]) == {"@coupon_code": "DIWALI10"}
    with pytest.raises(coupons.CouponError, match="no customer record"):
        coupons.broadcast_values(db, T, c, None, ["@offer_link"])


def test_a_send_is_recorded_once(db):
    c = make(db)
    coupons.record_send(db, T, c["id"], "L1", "b1")
    coupons.record_send(db, T, c["id"], "L1", "b1")
    assert len(db.rows("coupon_sends")) == 1


@pytest.mark.parametrize("mapping", [["@coupon_code"], ["name", "@offer_link"]])
def test_a_coupon_blank_needs_a_coupon(mapping):
    with pytest.raises(coupons.CouponError, match="Pick a coupon for the Coupon code and Offer link blanks"):
        coupons.check_mapping(mapping, None)
    coupons.check_mapping(mapping, "c1")
    coupons.check_mapping(["name"], None)


@pytest.mark.asyncio
async def test_scheduled_broadcast_fills_each_person_and_records_only_sent_ones():
    fake = FakeDB([LEAD_A, LEAD_B], [{"id": "phone-num-1", "meta_phone_number_id": "num-1", "number": "+91"}],
                  {"promo": [{"language": "en", "body_text": "Hi {{1}}, use {{2}} at {{3}}", "variations": [],
                              "status": "APPROVED"}]})
    coupon = {"id": "c1", "code": "DIWALI10"}
    recorded = []
    values = lambda db, t, c, lead_id, mapping: {"@coupon_code": c["code"], "@offer_link": f"https://s/{lead_id}?code=X"}
    send = AsyncMock(side_effect=[{"messages": [{"id": "w1"}]}, RuntimeError("Meta said no")])
    row = {**ROW, "coupon_id": "c1", "variable_mapping": ["", "@coupon_code", "@offer_link"]}
    with patch("app.services.broadcast_executor.get_supabase", return_value=fake), \
         patch("app.services.broadcast_executor.send_template_message", new=send), \
         patch("app.services.broadcast_executor.meter"), \
         patch("app.services.broadcast_executor.SenderPicker", _FixedPicker), \
         patch("app.services.broadcast_executor.new_lead_score_and_segment", return_value=(3, "C")), \
         patch.object(coupons, "for_broadcast", return_value=coupon), \
         patch.object(coupons, "broadcast_values", side_effect=values), \
         patch.object(coupons, "record_send", side_effect=lambda db, t, cid, lead, b: recorded.append((cid, lead, b))):
        await broadcast_executor.execute_broadcast(dict(row))
    first = send.await_args_list[0].kwargs["components"][-1]["parameters"]
    assert [p["text"] for p in first] == ["Alice", "DIWALI10", "https://s/lead-a?code=X"]
    assert recorded == [("c1", "lead-a", "broadcast-1")]          # Bob's send failed: not recorded


# ---------------------------------------------------------------- the bulk-send route

from tests import test_reach_pipeline as rp  # noqa: E402


class BulkSendCouponTests(rp.ReachBase):
    def code(self, **kw):
        return coupons.save_coupon(self.db, rp.T1, {"code": "DIWALI10", "kind": "pct", "value": 10,
                                                    "starts_at": (NOW - timedelta(days=1)).isoformat(),
                                                    "ends_at": (NOW + timedelta(days=2)).isoformat(), **kw}, "u1")

    def send(self, **extra):
        body = {"leads": [], "template_name": "diwali", "schedule_type": "now", "group_id": self.group, **extra}
        with patch("app.routes.upload.template_status", return_value="APPROVED"), \
                patch("app.routes.upload.get_best_number", new=AsyncMock(return_value={"id": "n1"})), \
                patch("app.routes.upload._execute_immediate_send", new=AsyncMock()) as run:
            return self.client.post("/api/v1/upload/bulk-send", json=body), run

    def test_a_coupon_blank_without_a_coupon_is_refused(self):
        res, run = self.send(variable_mapping=["", "@coupon_code"])
        self.assertEqual((res.status_code, res.json()["detail"]),
                         (400, "Pick a coupon for the Coupon code and Offer link blanks"))
        run.assert_not_called()

    def test_an_ended_or_other_business_code_is_refused(self):
        old = self.code(code="OLD", starts_at=(NOW - timedelta(days=3)).isoformat(),
                        ends_at=(NOW - timedelta(days=1)).isoformat())
        res, _ = self.send(coupon_id=old["id"], variable_mapping=["@coupon_code"])
        self.assertEqual((res.status_code, res.json()["detail"]), (400, "OLD has ended. Pick a code that's still on"))

    def test_send_now_passes_the_coupon_to_the_send(self):
        c = self.code()
        res, run = self.send(coupon_id=c["id"], variable_mapping=["", "@coupon_code"])
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(run.call_args.kwargs["coupon"]["code"], "DIWALI10")

    def test_a_scheduled_send_keeps_the_coupon_for_later(self):
        c = self.code()
        res, _ = self.send(coupon_id=c["id"], variable_mapping=["@coupon_code"], schedule_type="scheduled",
                           schedule_at=rp.day_time_iso(1))
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self.db.rows("scheduled_broadcasts")[0]["coupon_id"], c["id"])

    def test_a_coupon_no_blank_uses_is_refused_before_anything_goes_out(self):
        c = self.code()
        res, run = self.send(coupon_id=c["id"], variable_mapping=["", ""])
        self.assertEqual((res.status_code, res.json()["detail"]), (400, "Put the code in the message: use Coupon "
                                                                         "code or Offer link for a blank, or pick No coupon"))
        run.assert_not_called()
        self.assertEqual(self.db.rows("scheduled_broadcasts"), [])


@pytest.mark.parametrize("mapping", [[], ["name"], None])
def test_a_picked_coupon_must_be_in_the_message(mapping):
    """Otherwise everyone is recorded as "got the code" (and later reminded of it) without ever seeing it."""
    with pytest.raises(coupons.CouponError, match="Put the code in the message"):
        coupons.check_mapping(mapping, "c1")
