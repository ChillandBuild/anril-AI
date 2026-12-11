"""What the plan-usage views show for the two metrics that are live counts, and which metrics
nothing meters. One place, so the client's plan page, the operator console and both MCPs agree."""
from app.services.numbers_pool import numbers_pool_limit

# Nothing writes these counters, so they always read 0 and would only mislead.
NEVER_METERED = frozenset({"storage_gb", "ai_call_summary", "ai_call_scoring"})


def _live_numbers(db, tenant_id: str) -> tuple[int, int]:
    """(in use, included): the Numbers page's figures, archived numbers not counted."""
    rows = db.table("phone_numbers").select("id, status").eq("tenant_id", tenant_id).execute().data or []
    return sum(1 for r in rows if r.get("status") != "archived"), numbers_pool_limit(db, tenant_id)


def _live_seats(db, tenant_id: str) -> tuple[int, int]:
    """(in use, included): the Team page's figures."""
    from app.routes.rbac import _active_telecaller_count, _telecaller_seat_limit

    return _active_telecaller_count(db, tenant_id), _telecaller_seat_limit(db, tenant_id)


def live_usage_rows(tenant_id: str, db, rows: list[dict]) -> list[dict]:
    """The usage rows with phone_number and team_seat_active replaced by live counts and the
    never-metered metrics dropped. `rows` are tenant_usage_counters rows; a live metric with no row
    of its own is added when the plan includes it or something is in use."""
    used_numbers, included_numbers = _live_numbers(db, tenant_id)
    used_seats, included_seats = _live_seats(db, tenant_id)
    live = {
        "phone_number": (used_numbers, included_numbers),
        "team_seat_active": (used_seats, included_seats),
    }
    out: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        metric = row.get("metric")
        if metric in NEVER_METERED:
            continue
        if metric in live:
            seen.add(metric)
            row = {**row, "used": live[metric][0], "included": live[metric][1]}
        out.append(row)
    for metric, (used, included) in live.items():
        if metric not in seen and (included or used):
            out.append({"metric": metric, "used": used, "included": included, "hard_cap": None})
    return out
