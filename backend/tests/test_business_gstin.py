"""GST bills need a GSTIN: the staff counter refuses a GST bill without one, but every automatic path
(shop order, paid link) quietly makes a Simple bill, because the customer has already ordered or paid.
Also the Home card status (business_details_status)."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import business_details as svc
from app.services import orders
from app.services.orders import OrderError
from tests.test_orders import OrdersFake, T
from tests.test_shop_orders import ADDRESS, LEAD, TOKEN, db, shop_env  # noqa: F401  (fixtures)
from app.services import shop_orders

GSTIN = "33ABCDE1234F1Z5"


def _profile(**over):
    base = {k: "" for k in svc.TEXT_FIELDS + svc.BILL_FIELDS + svc.IMAGE_FIELDS}
    base |= {"gst_type": "regular", "prices_include_gst": True,
             "legal_name": "Shop", "address": "1 Main Rd", "phone": "9840012345"}
    return base | over


def _with(profile):
    return patch.object(svc, "get_business_details", return_value=profile)


def test_status_counts_missing_fields():
    with _with(_profile(legal_name="", address="", gstin="")):
        out = svc.business_details_status(T, object())
    assert out["finished"] is False
    assert (out["done"], out["total"]) == (1, 4)
    assert out["missing"] == ["name", "address", "gstin"]
    with _with(_profile(gstin=GSTIN)):
        out = svc.business_details_status(T, object())
    assert out == {"finished": True, "done": 4, "total": 4, "missing": []}


def test_gstin_not_needed_when_not_registered():
    with _with(_profile(gst_type="none", gstin="")):
        out = svc.business_details_status(T, object())
    assert out["finished"] is True and out["done"] == 4 and "gstin" not in out["missing"]


def test_composition_still_asks_for_gstin():
    with _with(_profile(gst_type="composition", gstin="")):
        assert svc.business_details_status(T, object())["missing"] == ["gstin"]


def test_charges_gst_false_without_gstin():
    with _with(_profile(gstin="")):
        assert svc.charges_gst(T, object()) is False
    with _with(_profile(gstin=GSTIN)):
        assert svc.charges_gst(T, object()) is True
    with _with(_profile(gstin=GSTIN, gst_type="none")):
        assert svc.charges_gst(T, object()) is False


def _bill(db, **over):
    data = {"mode": "now", "phone": "9840012345", "method": "cash", "bill_type": "gst",
            "items": [{"catalog_item_id": "kurti", "variant_id": "kurti-l", "qty": 1}]} | over
    with patch("app.services.inbound_lead.create_inbound_lead", return_value="lead-priya"):
        return asyncio.run(orders.create_bill(db, T, data))


def test_staff_gst_bill_refused_without_gstin(db):
    """Chosen at the counter: the staff route says why, instead of quietly making a Simple bill."""
    from fastapi import HTTPException
    from app.routes import orders as orders_route
    payload = orders_route.NewBillIn(mode="now", phone="9840012345", method="cash", bill_type="gst",
                                     items=[{"catalog_item_id": "kurti", "variant_id": "kurti-l", "qty": 1}])
    with _with(_profile(gstin="")), patch.object(orders_route, "get_supabase", return_value=db):
        with pytest.raises(HTTPException) as e:
            asyncio.run(orders_route.create_bill(payload, ctx={"tenant_id": T, "user_id": "u1", "role": "owner"}))
    assert e.value.status_code == 400 and e.value.detail == "GST bills need your GSTIN. Add it in Business details first."
    assert db.rows("deals") == []


def test_service_gst_bill_without_gstin_becomes_simple_never_fails(db):
    """The WhatsApp shop and the staff route share orders.create_bill: there it never fails on a missing GSTIN."""
    with _with(_profile(gstin="")):
        out = _bill(db)
    assert next(d for d in db.rows("deals") if d["id"] == out["order"]["id"])["bill_type"] == "simple"


def test_staff_simple_bill_without_gstin_still_works(db):
    with _with(_profile(gstin="")):
        out = _bill(db, bill_type="simple")
    assert next(d for d in db.rows("deals") if d["id"] == out["order"]["id"])["bill_type"] == "simple"


def test_bill_with_no_type_chosen_is_not_refused(db):
    """An older app that sends no bill_type: the route model leaves it None, so no refusal."""
    from app.routes.orders import NewBillIn
    assert NewBillIn.model_fields["bill_type"].default is None
    with _with(_profile(gstin="")):
        out = _bill(db, bill_type=None)
    assert next(d for d in db.rows("deals") if d["id"] == out["order"]["id"])["bill_type"] == "simple"


def test_shop_order_without_gstin_makes_simple_bill(db, shop_env):  # noqa: F811
    with _with(_profile(gstin="")):
        out = asyncio.run(shop_orders.place(db, T, LEAD, TOKEN, {
            "client_ref": "ref-shop-0001", "payment": "online", "address": dict(ADDRESS)}))
    assert out["payment"] == "online"
    assert db.rows("deals")[-1]["bill_type"] == "simple"


@pytest.mark.parametrize("gst_type", ["regular", "composition", "none"])
def test_bill_options_say_the_gst_type(db, gst_type):
    """The New bill page needs it: only a regular shop is told to add a GSTIN."""
    with _with(_profile(gstin="", gst_type=gst_type)):
        assert orders.bill_options(db, T)["gst_type"] == gst_type
