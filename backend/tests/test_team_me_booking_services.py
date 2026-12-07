"""/team/me tells the phone bar whether the business has an active booking service."""
from app.routes import team


class _Q:
    def __init__(self, data=None, boom=False):
        self.data, self.boom, self.calls = data or [], boom, []

    def table(self, name):
        self.calls.append(("table", name))
        return self

    def select(self, *a):
        return self

    def eq(self, k, v):
        self.calls.append((k, v))
        return self

    def limit(self, n):
        self.calls.append(("limit", n))
        return self

    def execute(self):
        if self.boom:
            raise RuntimeError("db down")
        return self


def test_true_when_an_active_service_exists_and_query_is_tiny_and_tenant_scoped():
    db = _Q([{"id": "s1"}])
    assert team.has_booking_services_or_unknown(db, "t-1") is True
    assert ("table", "booking_services") in db.calls
    assert ("tenant_id", "t-1") in db.calls and ("active", True) in db.calls and ("limit", 1) in db.calls


def test_false_when_none():
    assert team.has_booking_services_or_unknown(_Q([]), "t-1") is False


def test_failed_read_is_unknown_not_false():
    assert team.has_booking_services_or_unknown(_Q(boom=True), "t-1") is None
