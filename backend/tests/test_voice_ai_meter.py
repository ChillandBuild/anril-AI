"""The Bulk Calls AI meter against an in-memory stand-in for Supabase.

Example: AstroTamil has 2 AI calls this month (800 ms over 4 replies, 1200 ms over 1 reply) -> weighted
average 880 ms. Another client's rows never leak into the numbers.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import voice_ai_meter as meter  # noqa: E402

T1 = "aaaaaaaa-0000-0000-0000-000000000001"
T2 = "bbbbbbbb-0000-0000-0000-000000000002"
SINCE = "2026-11-30T18:30:00+00:00"


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db, table):
        self.db, self.table, self.filters, self.orders, self.window = db, table, [], [], None
        db.requests.append(table)

    def select(self, _cols="*"):
        return self

    def eq(self, col, val):
        self.filters.append(lambda r: r.get(col) == val)
        return self

    def in_(self, col, vals):
        self.filters.append(lambda r: r.get(col) in vals)
        return self

    def gte(self, col, val):
        self.filters.append(lambda r: r.get(col) is not None and r.get(col) >= val)
        return self

    def order(self, col):
        self.orders.append(col)
        return self

    def range(self, start, end):
        self.window = (start, end + 1)
        return self

    def execute(self):
        if self.db.broken:
            raise RuntimeError("database down")
        hit = [r for r in self.db.tables.get(self.table, []) if all(f(r) for f in self.filters)]
        for col in reversed(self.orders):
            hit.sort(key=lambda r: r.get(col) or "")
        if self.window:
            hit = hit[self.window[0]:self.window[1]]
        return _Result([dict(r) for r in hit])


class _Rpc:
    def __init__(self, db, name, args):
        self.db, self.name, self.args = db, name, args

    def execute(self):
        if self.db.broken:
            raise RuntimeError("database down")
        return _Result(self.db.rpc_rows)


class FakeDB:
    def __init__(self, ai=(), calls=(), rpc_rows=None, broken=False):
        self.tables = {"voice_ai_calls": list(ai), "voice_campaign_calls": list(calls)}
        self.rpc_rows, self.broken, self.requests, self.rpc_args = rpc_rows or [], broken, [], []

    def table(self, name):
        return _Query(self, name)

    def rpc(self, name, args):
        self.rpc_args.append((name, args))
        return _Rpc(self, name, args)


def _ai(n, tenant=T1, campaign="c1", **over):
    row = {"id": f"ai{n:05d}", "tenant_id": tenant, "campaign_id": campaign, "call_row_id": f"call{n:05d}",
           "seconds": 100, "replies": 0, "reply_ms_avg": None, "reply_ms_max": None, "interruptions": 0,
           "cut_off": False, "failed": False, "est_provider_inr": 1.0,
           "created_at": f"2026-12-01T10:{n % 60:02d}:00+00:00"}
    row.update(over)
    return row


def _call(n, tenant=T1, **over):
    row = {"id": f"call{n:05d}", "tenant_id": tenant, "result": "no_answer", "ai_handover": None,
           "ai_note": None, "cost_inr": 0.5, "connect_cost_inr": 0.25}
    row.update(over)
    return row


def _month_db(**kw):
    ai = [
        _ai(1, seconds=125, replies=4, reply_ms_avg=800, reply_ms_max=1500, interruptions=2, cut_off=True,
            est_provider_inr=1.2),
        _ai(2, seconds=100, replies=1, reply_ms_avg=1200, reply_ms_max=2100, interruptions=1, failed=True,
            est_provider_inr=0.8),
        _ai(3, seconds=30),
        _ai(4, tenant=T2, seconds=9999, interruptions=50, cut_off=True),
    ]
    calls = [
        _call(1, result="interested", ai_handover="warm", ai_note="2 reports for his son"),
        _call(2, result="not_interested"),
        _call(3, result="interested", ai_handover="none_free"),
        _call(4, tenant=T2, result="interested", ai_handover="blind", ai_note="x"),
    ]
    rpc = [{"calls": 3, "seconds": 255, "provider_inr": "2.00", "line_inr": "2.25"}]
    return FakeDB(ai=ai, calls=calls, rpc_rows=rpc, **kw)


def test_month_meter_sums_and_outcomes():
    db = _month_db()
    out = meter.month_meter(db, T1, SINCE)
    assert out["calls"] == 3
    assert out["minutes"] == 4              # 255 // 60
    assert out["provider_rupees"] == 2.0 and out["line_rupees"] == 2.25
    assert out["outcomes"] == {"interested": 2, "not_interested": 1, "handed_over": 1, "order_notes": 1, "failed": 1}
    assert out["quality"]["interruptions"] == 3
    assert out["quality"]["cut_off"] == 1
    assert out["quality"]["reply_ms_max"] == 2100
    assert db.rpc_args == [("voice_ai_month_usage", {"p_tenant_id": T1, "p_since": SINCE})]


def test_reply_average_is_weighted_by_replies():
    out = meter.month_meter(_month_db(), T1, SINCE)
    assert out["quality"]["reply_ms_avg"] == 880   # (800*4 + 1200*1) / 5


def test_tenant_isolation_other_clients_rows_never_count():
    db = _month_db()
    out = meter.month_meter(db, T2, SINCE)
    assert out["quality"]["interruptions"] == 50
    assert out["outcomes"]["handed_over"] == 1 and out["outcomes"]["order_notes"] == 1
    # the lookup of the call rows is tenant-filtered too: T1 asking cannot see T2's call row
    db.tables["voice_ai_calls"].append(_ai(5, call_row_id="call00004"))
    assert meter.month_meter(db, T1, SINCE)["outcomes"]["handed_over"] == 1


def test_month_meter_ignores_rows_before_the_month():
    db = _month_db()
    db.tables["voice_ai_calls"].append(_ai(9, created_at="2026-11-01T00:00:00+00:00", interruptions=7))
    assert meter.month_meter(db, T1, SINCE)["quality"]["interruptions"] == 3


def test_no_replies_gives_no_average():
    db = FakeDB(ai=[_ai(1)], calls=[_call(1)], rpc_rows=[{"calls": 1, "seconds": 59, "provider_inr": 0, "line_inr": 0}])
    out = meter.month_meter(db, T1, SINCE)
    assert out["quality"]["reply_ms_avg"] is None and out["quality"]["reply_ms_max"] is None
    assert out["minutes"] == 0


def test_month_meter_pages_past_the_1000_row_cap_and_chunks_call_lookups():
    n = 2300
    ai = [_ai(i, interruptions=1, created_at=f"2026-12-01T10:00:00.{i:06d}+00:00") for i in range(n)]
    calls = [_call(i, result="interested") for i in range(n)]
    db = FakeDB(ai=ai, calls=calls, rpc_rows=[{"calls": n, "seconds": 0, "provider_inr": 0, "line_inr": 0}])
    out = meter.month_meter(db, T1, SINCE)
    assert out["quality"]["interruptions"] == n
    assert out["outcomes"]["interested"] == n
    assert db.requests.count("voice_ai_calls") == 3            # 1000 + 1000 + 300
    assert db.requests.count("voice_campaign_calls") == 12     # 2300 ids in chunks of 200


def test_campaign_meter_filters_campaign_and_sums_line_rupees():
    ai = [_ai(1, seconds=125, est_provider_inr=1.2, replies=2, reply_ms_avg=500, reply_ms_max=700),
          _ai(2, seconds=60, est_provider_inr=0.8, failed=True),
          _ai(3, campaign="other", seconds=600, est_provider_inr=9),
          _ai(4, tenant=T2, seconds=600, est_provider_inr=9)]
    calls = [_call(1, result="interested", ai_handover="blind", ai_note="n", cost_inr=1.0, connect_cost_inr=0.5),
             _call(2, cost_inr=None, connect_cost_inr=0.25),
             _call(3, cost_inr=100, connect_cost_inr=100)]
    out = meter.campaign_meter(FakeDB(ai=ai, calls=calls), T1, "c1")
    assert out["calls"] == 2
    assert out["minutes"] == 3                  # 185 // 60
    assert out["provider_rupees"] == 2.0
    assert out["line_rupees"] == 1.75           # 1.0 + 0.5 + 0 + 0.25
    assert out["outcomes"] == {"interested": 1, "not_interested": 0, "handed_over": 1, "order_notes": 1, "failed": 1}
    assert out["quality"]["reply_ms_avg"] == 500


def test_campaign_meter_other_tenant_sees_nothing():
    db = FakeDB(ai=[_ai(1)], calls=[_call(1)])
    out = meter.campaign_meter(db, T2, "c1")
    assert out["calls"] == 0 and out["minutes"] == 0


def test_failed_read_gives_zeros_for_both_views():
    zero = meter._zero()
    assert meter.month_meter(_month_db(broken=True), T1, SINCE) == zero
    assert meter.campaign_meter(_month_db(broken=True), T1, "c1") == zero
    assert zero["calls"] == 0 and zero["quality"]["reply_ms_avg"] is None
