"""Meta's 24-hour free-reply window is per business number: writing to number A opens a window with A only.
wa_windows remembers, per (business number, customer), when the customer last wrote, so a template from A to someone
who wrote to A and then to B is still inside A's window (Meta doesn't count it toward the messaging limit)."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import wa_windows

T0 = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)


class _Db:
    """Holds whatsapp_windows rows; implements the RPC upsert (never moving time back) and the lookup chain."""

    def __init__(self):
        self.rows: dict[tuple, datetime] = {}
        self.fail = False

    def rpc(self, name, params):
        assert name == "note_whatsapp_inbound"
        if self.fail:
            raise RuntimeError("db down")
        at = datetime.fromisoformat(params["p_at"])
        for r in params["p_recipients"]:
            if r:
                key = (params["p_tenant"], params["p_number"], r)
                self.rows[key] = max(self.rows.get(key, at), at)
        return MagicMock(execute=MagicMock(return_value=MagicMock(data=None)))

    def table(self, name):
        assert name == "whatsapp_windows"
        if self.fail:
            raise RuntimeError("db down")
        db, filters = self, {}

        class _Q:
            def select(self, *_a):
                return self

            def eq(self, col, val):
                filters[col] = val
                return self

            def in_(self, col, vals):
                filters[col] = list(vals)
                return self

            def execute(self):
                return MagicMock(data=[
                    {"last_inbound_at": at.isoformat()} for (t, n, r), at in db.rows.items()
                    if t == filters["tenant_id"] and n == filters["meta_phone_number_id"] and r in filters["recipient"]
                ])
        return _Q()


def _wrote(db, number, phone="+919876543210", at=T0, user_id=None, tenant="t1"):
    wa_windows.note_inbound(db, tenant, number, phone, user_id, at)


def _open(db, number, to="+919876543210", now=T0 + timedelta(hours=4), tenant="t1"):
    return wa_windows.window_open(db, tenant, number, to, now=now)


def test_writing_to_a_then_b_keeps_both_windows_open():
    db = _Db()
    _wrote(db, "A", at=T0)
    _wrote(db, "B", at=T0 + timedelta(hours=1))
    assert _open(db, "A") and _open(db, "B")


def test_a_window_is_per_number():
    db = _Db()
    _wrote(db, "B")
    assert not _open(db, "A")


def test_a_window_is_per_business():
    db = _Db()
    _wrote(db, "A", tenant="t1")
    assert not _open(db, "A", tenant="t2")


def test_window_closes_an_hour_early_to_stay_on_the_safe_side():
    """Meta counts at delivery: a template sent in the last minutes can arrive after the window shut."""
    db = _Db()
    _wrote(db, "A")
    assert _open(db, "A", now=T0 + timedelta(hours=22, minutes=59))
    assert not _open(db, "A", now=T0 + timedelta(hours=23, minutes=1))
    assert not _open(db, "A", now=T0 + timedelta(hours=25))


def test_a_late_or_repeated_webhook_never_moves_the_time_back():
    db = _Db()
    _wrote(db, "A", at=T0 + timedelta(hours=5))
    _wrote(db, "A", at=T0)  # Meta retried an older message
    assert _open(db, "A", now=T0 + timedelta(hours=27))


def test_phone_forms_match():
    db = _Db()
    _wrote(db, "A", phone="919876543210")
    assert _open(db, "A", to="+919876543210")
    assert _open(db, "A", to="98765 43210")


def test_whatsapp_id_and_phone_are_both_recorded():
    db = _Db()
    _wrote(db, "A", phone="+919876543210", user_id="IN.abc123")
    assert _open(db, "A", to="IN.abc123")
    assert _open(db, "A", to="+919876543210")


def test_someone_who_never_wrote_or_a_db_error_counts_as_closed():
    db = _Db()
    assert not _open(db, "A")
    _wrote(db, "A")
    db.fail = True
    assert not _open(db, "A")


def test_recording_never_raises():
    db = _Db()
    db.fail = True
    _wrote(db, "A")  # no exception
    wa_windows.note_inbound(db, "t1", "", "+919876543210", None, T0)  # no number: nothing to record
    wa_windows.note_inbound(db, "t1", "A", None, None, T0)  # nobody to record


def _router_db():
    db = MagicMock()
    numbers = MagicMock()
    numbers.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value = \
        MagicMock(data=[{"id": "row-a", "tenant_id": "t1"}])
    log = MagicMock()
    db.table.side_effect = lambda name: {"phone_numbers": numbers, "template_send_log": log}[name]
    return db, log


def test_template_counting_skips_someone_inside_that_numbers_window():
    from unittest.mock import patch
    from app.services import outbound_router
    db, log = _router_db()
    with patch.object(outbound_router, "get_supabase", return_value=db), \
         patch.object(outbound_router.wa_windows, "window_open", return_value=True) as is_open:
        outbound_router.count_template_send("A", "t1", "+919876543210", "wamid.1")
    is_open.assert_called_once_with(db, "t1", "A", "+919876543210")
    log.insert.assert_not_called()
    with patch.object(outbound_router, "get_supabase", return_value=db), \
         patch.object(outbound_router.wa_windows, "window_open", return_value=False):
        outbound_router.count_template_send("A", "t1", "+919876543210", "wamid.2")
    assert log.insert.call_args.args[0]["recipient"] == "+919876543210"


def test_old_windows_are_pruned():
    db = MagicMock()
    wa_windows.prune(db, now=T0)
    db.table.assert_called_with("whatsapp_windows")
    cutoff = db.table.return_value.delete.return_value.lt.call_args.args
    assert cutoff == ("last_inbound_at", (T0 - timedelta(days=2)).isoformat())


class _RoutingDb:
    """whatsapp_windows + phone_numbers for open_number_for."""

    def __init__(self, windows, numbers):
        self.windows, self.numbers = windows, numbers

    def table(self, name):
        rows = self.windows if name == "whatsapp_windows" else self.numbers
        filters, negs, ins = {}, {}, {}

        class _Q:
            def select(self, *_a):
                return self

            def eq(self, col, val):
                filters[col] = val
                return self

            def neq(self, col, val):
                negs[col] = val
                return self

            def in_(self, col, vals):
                ins[col] = list(vals)
                return self

            def execute(self):
                out = [r for r in rows
                       if all(r.get(c) == v for c, v in filters.items())
                       and all(r.get(c) != v for c, v in negs.items())
                       and all(r.get(c) in v for c, v in ins.items())]
                return MagicMock(data=out)
        return _Q()


def _win(number, hours_ago, tenant="t1", recipient="+919876543210"):
    return {"tenant_id": tenant, "meta_phone_number_id": number, "recipient": recipient,
            "last_inbound_at": (NOW - timedelta(hours=hours_ago)).isoformat()}


def _num(number, tenant="t1", status="active"):
    return {"tenant_id": tenant, "meta_phone_number_id": number, "status": status}


NOW = T0 + timedelta(days=1)
NUMBERS = [_num("MAIN"), _num("B"), _num("C")]


def _route(windows, numbers=NUMBERS, to="+919876543210", default="MAIN", tenant="t1"):
    return wa_windows.open_number_for(_RoutingDb(windows, numbers), tenant, to, default, now=NOW)


def test_main_number_wins_while_its_window_is_open():
    """Switching would start a second chat on the customer's phone for no reason."""
    assert _route([_win("MAIN", 5), _win("B", 1)]) == "MAIN"


def test_free_text_goes_from_the_number_the_customer_wrote_to():
    assert _route([_win("B", 3)]) == "B"
    assert _route([_win("B", 6), _win("C", 2)]) == "C"   # most recent open one


def test_no_open_window_means_no_choice():
    assert _route([]) is None
    assert _route([_win("B", 30)]) is None


def test_routing_uses_the_full_24_hours():
    """Unlike counting, no early close: at 23h30 the backup's window still takes free text."""
    assert _route([_win("B", 23.5)]) == "B"


def test_archived_or_another_businesss_number_is_never_used():
    assert _route([_win("B", 1)], numbers=[_num("MAIN"), _num("B", status="archived")]) is None
    assert _route([_win("X", 1, tenant="t2")], numbers=NUMBERS + [_num("X", tenant="t2")]) is None


def test_routing_never_raises():
    db = MagicMock()
    db.table.side_effect = RuntimeError("db down")
    assert wa_windows.open_number_for(db, "t1", "+919876543210", "MAIN") is None
