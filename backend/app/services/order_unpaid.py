"""New bill hint: the picked customer already owes on an order ("1 unpaid order · Open it").

Unpaid = the same rule as "Still to collect" on Orders: not paid in full or cancelled, an advance
taken or a pay link sent (payment_state waiting/advance), with a balance left. Only a read: nothing
here changes an order (P77 "Add to this bill" records the payment in orders.settle_previous_balance)."""
from app.services.deals import balance_paise
from app.services.orders import order_label, payment_state
from app.services.reports_common import paged


def unpaid_for_lead(db, tenant_id: str, lead_id: str) -> dict:
    """{"unpaid_orders": n, "unpaid_order_id", "unpaid_balance_paise", "unpaid_order_label"} -- the last
    three for the newest unpaid order (None / 0 when there is none). This tenant's orders only."""
    rows = paged(lambda: db.table("deals").select("id,deal_number,stage,total_paise,paid_paise,created_at")
                 .eq("tenant_id", tenant_id).eq("lead_id", lead_id).not_.in_("stage", ["won", "lost"]))
    unpaid = [d for d in rows if payment_state(d) in ("waiting", "advance") and balance_paise(d) > 0]
    unpaid.sort(key=lambda d: str(d.get("created_at") or ""), reverse=True)
    newest = unpaid[0] if unpaid else None
    return {"unpaid_orders": len(unpaid), "unpaid_order_id": newest["id"] if newest else None,
            "unpaid_balance_paise": balance_paise(newest) if newest else 0,
            "unpaid_order_label": order_label(newest) if newest else None}
