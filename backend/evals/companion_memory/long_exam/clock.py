"""Exam only: lets the app and Mem0 believe it is the case's own date. Never imported by the app."""
import sys
from contextlib import contextmanager
from datetime import datetime

REAL = datetime


class CaseClock:
    def __init__(self):
        self.at = None

    def time(self):
        return self.at.timestamp()

    def __getattr__(self, name):   # monotonic, sleep, ...: the real ones
        import time
        return getattr(time, name)


def _fake(clock):
    class Meta(type):
        def __instancecheck__(cls, value):
            return isinstance(value, REAL)

    class CaseDatetime(REAL, metaclass=Meta):
        @classmethod
        def now(cls, tz=None):
            here = clock.at.astimezone(tz)
            return here if tz else here.replace(tzinfo=None)

        @classmethod
        def utcnow(cls):
            from datetime import timezone
            return cls.now(timezone.utc).replace(tzinfo=None)

        @classmethod
        def today(cls):
            return cls.now()

    return CaseDatetime


@contextmanager
def installed(clock):
    """Swaps the datetime name in loaded app.companion and mem0 modules, and the host's time module."""
    import mem0.memory.main  # noqa: F401  (loaded first, so its own names are swapped too)
    from app.companion import engine  # noqa: F401
    from app.companion.memory_v3 import mem0_deliveries, mem0_host, native_adapter  # noqa: F401

    fake, changed = _fake(clock), []

    def swap(module, name, value):
        changed.append((module, name, getattr(module, name)))
        setattr(module, name, value)

    for name, module in list(sys.modules.items()):
        if name.startswith(("app.companion", "mem0.")) and getattr(module, "datetime", None) is REAL:
            swap(module, "datetime", fake)
    swap(mem0_host, "time", clock)
    try:
        yield
    finally:
        for module, name, value in reversed(changed):
            setattr(module, name, value)
