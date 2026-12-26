"""Shared helpers for the offline memory tests."""

from datetime import datetime, timedelta

from app.companion.memory_v3.contracts import Scope

BASE = datetime.fromisoformat("2026-12-22T10:00:00+05:30")


class Clock:
    def __init__(self):
        self.now = BASE.timestamp()

    def __call__(self):
        return self.now


def claim(mid, quote, value, kind="fact", subject="self", **extra):
    return {"message_id": mid, "quote": quote, "value": value, "kind": kind, "subject": subject, **extra}


def scope(tenant="t1", user="u1", agent="a1", profile=None, conversation="c1"):
    return Scope(tenant, user, profile or user, agent, conversation)


def message(mid, content, seconds=0, role="user"):
    return {"id": mid, "role": role, "content": content, "ts": (BASE + timedelta(seconds=seconds)).isoformat()}
