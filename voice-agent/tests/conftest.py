import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ROW = "11111111-2222-3333-4444-555555555555"


class FakeAnril:
    """Answers by path. A value may be a dict, an Exception (raised), or a list used one item per call."""

    def __init__(self, **responses):
        self.responses, self.posts, self.closed = responses, [], False

    async def post(self, path, row, body=None):
        self.posts.append((path, body))
        r = self.responses.get(path, {"ok": True})
        if isinstance(r, list):
            r = r.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def paths(self):
        return [p for p, _ in self.posts]

    async def close(self):
        self.closed = True


class FakeControl:
    def __init__(self, transfer_error=None, status="completed"):
        self.calls, self.transfer_error, self.status = [], transfer_error, status

    async def warm_transfer(self, **kw):
        self.calls.append(("warm", kw))
        if self.transfer_error:
            raise self.transfer_error
        return SimpleNamespace(request_id="req1")

    async def blind_transfer(self, **kw):
        self.calls.append(("blind", kw))
        if self.transfer_error:
            raise self.transfer_error
        return SimpleNamespace(request_id="req1")

    async def hangup(self, **kw):
        self.calls.append(("hangup", kw))

    async def wait_for_transfer(self, request_id, **kw):
        self.calls.append(("wait", request_id))
        return SimpleNamespace(status=self.status)


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


@pytest.fixture
def session():
    return {"row": ROW, "handover": "warm", "transfer_caller_id": "917948568665", "person_name": "Ravi",
            "transcript": "full", "max_seconds": 300, "voice": "Kore", "system_prompt": "p",
            "gemini_api_key": "AIzaSECRETKEY123"}


async def no_sleep(_s):
    return None
