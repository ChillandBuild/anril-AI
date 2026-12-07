"""Reports > Money wave 5: average bill, discounts, how they paid."""
import io

from openpyxl import load_workbook

from reports_seed import PERIOD, T1, T2, at, seed, seed_money
from fake_supabase import FakeSupabase
from app.services import reports_money
from app.services.reports_common import Flags

ALL, NONE = Flags(True, True), Flags(False, False)


def db_with(*deals):
    d = FakeSupabase()
    for i, (paise, discount, day, tenant) in enumerate(deals):
        d.add("deals", id=f"W{i}", tenant_id=tenant, stage="won", lead_id=None, total_paise=paise, gst_paise=0,
              paid_paise=paise, refunded_paise=0, discount_paise=discount, won_at=at(day))
    return d


def test_avg_bill_and_discounts():
    d = db_with((30_000, 1_000, 11, T1), (60_000, 0, 12, T1), (90_000, 500, 13, T1),
                (99_000, 9_000, 20, T1), (99_000, 9_000, 12, T2))
    nums, _ = reports_money.compute(d, T1, PERIOD, ALL)
    assert nums["orders"] == 3 and nums["avg_bill_paise"] == 60_000
    assert nums["discounts_paise"] == 1_500 and nums["discounted_orders"] == 2


def test_no_orders_no_avg_bill():
    nums, _ = reports_money.compute(FakeSupabase(), T1, PERIOD, ALL)
    assert "avg_bill_paise" not in nums and nums["discounts_paise"] == 0 and nums["discounted_orders"] == 0


def test_payment_split_nets_refund():
    d = seed_money(seed(FakeSupabase()))
    rows = reports_money.payment_split(d, T1, PERIOD)
    upi = next(r for r in rows if r["method"] == "upi")
    assert upi == {"method": "upi", "label": "UPI", "received_paise": 118_000, "paid_back_paise": 5_000, "net_paise": 113_000}
    assert [r["label"] for r in rows] == sorted(r["label"] for r in rows)


def test_excel_payment_split_sheet_unchanged():
    d = seed_money(seed(FakeSupabase()))
    wb = load_workbook(io.BytesIO(reports_money.accountant_excel(d, T1, "2026-10")[0]))
    assert [list(r) for r in wb["Payment split"].values] == [
        ["Paid by", "Received (₹)", "Paid back (₹)", "Net (₹)"], ["Cash", 500, 0, 500], ["UPI", 1180, 50, 1130], ["Total", 1680, 50, 1630]]


def test_report_has_split_and_hides_from_staff():
    d = seed_money(seed(FakeSupabase()))
    out = reports_money.report(d, T1, PERIOD, False, ALL)
    assert {r["method"] for r in out["payment_split"]} == {"cash", "upi"} and "avg_bill_paise" in out["period"]
    hidden = reports_money.report(d, T1, PERIOD, False, NONE)
    assert hidden["money_hidden"] is True and "payment_split" not in hidden
