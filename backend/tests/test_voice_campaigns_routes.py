"""Bulk Calls routes (what the client's screen calls), against an in-memory stand-in for Supabase.

Example: AstroTamil uploads a recording, previews "Chennai buyers" (3 people, one asked not to be called),
creates "New year offer" and presses Start; the same routes refuse another client's campaign with a 404.
"""
import copy
import io
import sys
import uuid
import wave
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes import voice_campaigns as vc  # noqa: E402
from app.services import reach_audience  # noqa: E402
from app.services.voice_campaign_common import BulkCallsConfig, CALLS, CAMPAIGNS  # noqa: E402

TENANT = "aaaaaaaa-0000-0000-0000-000000000001"
OTHER = "bbbbbbbb-0000-0000-0000-000000000002"
HOST = "https://x.supabase.co/storage/v1/object/public/voice-campaign-audio"
GOOD_AUDIO = f"{HOST}/{TENANT}/{'a1' * 16}.wav"


class _Result:
    def __init__(self, data, count=None):
        self.data, self.count = data, count


class _Query:
    """The few supabase query-builder calls the routes make, over plain lists of dicts."""

    def __init__(self, db, table):
        self.db, self.table = db, table
        self.filters, self.orders, self.op, self.payload = [], [], "select", None
        self.want_count, self.cap, self.window = False, None, None

    def select(self, _cols="*", count=None):
        self.want_count = count == "exact"
        return self

    def insert(self, payload):
        self.op, self.payload = "insert", payload
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def delete(self):
        self.op = "delete"
        return self

    def eq(self, col, val):
        self.filters.append(lambda r: r.get(col) == val)
        return self

    def neq(self, col, val):
        self.filters.append(lambda r: r.get(col) != val)
        return self

    def in_(self, col, vals):
        self.filters.append(lambda r: r.get(col) in vals)
        return self

    def is_(self, col, _null):
        self.filters.append(lambda r: r.get(col) is None)
        return self

    def gte(self, col, val):
        self.filters.append(lambda r: r.get(col) is not None and r.get(col) >= val)
        return self

    def order(self, col, desc=False):
        self.orders.append((col, desc))
        return self

    def range(self, start, end):
        self.window = (start, end + 1)
        return self

    def limit(self, n):
        self.cap = n
        return self

    def execute(self):
        rows = self.db.tables.setdefault(self.table, [])
        if self.op == "insert":
            new = [dict(p) for p in (self.payload if isinstance(self.payload, list) else [self.payload])]
            for row in new:
                row.setdefault("id", str(uuid.uuid4()))
            rows.extend(new)
            self.db.inserts.append((self.table, len(new)))
            return _Result(new)
        hit = [r for r in rows if all(f(r) for f in self.filters)]
        if self.op == "update":
            for r in hit:
                r.update(self.payload)
            return _Result([dict(r) for r in hit])
        if self.op == "delete":
            self.db.tables[self.table] = [r for r in rows if r not in hit]
            return _Result([dict(r) for r in hit])
        for col, desc in reversed(self.orders):
            hit.sort(key=lambda r: (r.get(col) is None, r.get(col)), reverse=desc)
        total = len(hit)
        if self.window:
            hit = hit[self.window[0]:self.window[1]]
        if self.cap is not None:
            hit = hit[: self.cap]
        return _Result([dict(r) for r in hit], total if self.want_count else None)


class _Bucket:
    def __init__(self, db, name):
        self.db, self.name = db, name

    def upload(self, path, content, options=None):
        self.db.uploads.append((self.name, path, len(content), (options or {}).get("content-type")))

    def get_public_url(self, path):
        return f"https://x.supabase.co/storage/v1/object/public/{self.name}/{path}"


class _Storage:
    def __init__(self, db):
        self.db = db

    def from_(self, name):
        return _Bucket(self.db, name)


class FakeDB:
    def __init__(self, **tables):
        self.tables = {k: copy.deepcopy(v) for k, v in tables.items()}
        self.inserts, self.uploads = [], []
        self.rpc_calls, self.fail_connect_counts = [], False
        self.storage = _Storage(self)

    def table(self, name):
        return _Query(self, name)

    def rpc(self, fn, params):
        """voice_campaign_counts (migration 357): people per (campaign, status, result) for ONE tenant."""
        assert fn in ("voice_campaign_counts", "voice_campaign_connect_counts")
        if fn == "voice_campaign_connect_counts":  # migration 360: people per (campaign, connect_status)
            if self.fail_connect_counts:
                raise RuntimeError("rpc down")
            by_status: dict[tuple, int] = {}
            for r in self.tables.get(CALLS, []):
                if (r["tenant_id"] == params["p_tenant_id"] and r["campaign_id"] in params["p_campaign_ids"]
                        and r.get("connect_status")):
                    key = (r["campaign_id"], r["connect_status"])
                    by_status[key] = by_status.get(key, 0) + 1
            rows = [{"campaign_id": c, "connect_status": s, "people": n} for (c, s), n in by_status.items()]
            self.rpc_calls.append(fn)
            return type("_Rpc", (), {"execute": lambda _self: _Result(rows)})()
        groups: dict[tuple, int] = {}
        for r in self.tables.get(CALLS, []):
            if r["tenant_id"] == params["p_tenant_id"] and r["campaign_id"] in params["p_campaign_ids"]:
                key = (r["campaign_id"], r["status"], r.get("result"))
                groups[key] = groups.get(key, 0) + 1
        data = [{"campaign_id": c, "status": s, "result": res, "people": n} for (c, s, res), n in groups.items()]
        return type("_Rpc", (), {"execute": lambda _self: _Result(data)})()


def _campaign(cid=None, tenant=TENANT, status="draft", name="New year offer", **over):
    row = {"id": cid or str(uuid.uuid4()), "tenant_id": tenant, "name": name, "status": status,
           "stop_reason": None, "total_count": 0, "audio_seconds": 20, "caller_id": "917948568665",
           "audio_url": GOOD_AUDIO, "created_at": "2026-11-30T10:00:00+00:00", "started_at": None,
           "finished_at": None}
    row.update(over)
    return row


def _call(campaign_id, phone, status="queued", result=None, tenant=TENANT, **over):
    row = {"id": str(uuid.uuid4()), "campaign_id": campaign_id, "tenant_id": tenant, "phone": phone,
           "name": None, "lead_id": None, "status": status, "result": result, "ended_at": None,
           "created_at": f"2026-11-30T10:00:{len(phone) % 60:02d}+00:00"}
    row.update(over)
    return row


def _lead(phone, name="Lakshmi", tenant=TENANT, **over):
    row = {"id": str(uuid.uuid4()), "tenant_id": tenant, "phone": phone, "name": name,
           "opted_out": False, "call_status": None, "deleted_at": None}
    row.update(over)
    return row


@pytest.fixture
def env(monkeypatch):
    """A tiny app with the router mounted; the signed-in client is whoever env.tenant says."""
    state = type("Env", (), {})()
    state.tenant = TENANT
    state.db = FakeDB(**{"leads": [], CAMPAIGNS: [], CALLS: []})
    state.config = BulkCallsConfig(enabled=True, caller_id="917948568665", monthly_answered_cap=2000)
    state.dispatched = []
    app = FastAPI()
    app.include_router(vc.router, prefix="/vc")
    ctx = lambda: {"tenant_id": state.tenant, "user_id": None}  # noqa: E731
    app.dependency_overrides[vc.require_manage] = ctx
    app.dependency_overrides[vc.require_view] = ctx
    monkeypatch.setattr(vc, "get_supabase", lambda: state.db)
    monkeypatch.setattr(vc, "get_bulk_calls_config", lambda _t: state.config)
    state.telecallers = {"with_mobile": 3, "free_now": 2, "free_names": ["Lakshmi", "Priya"]}
    state.telecaller_error = None

    def fake_ready(_db, _tenant, now=None):
        if state.telecaller_error:
            raise state.telecaller_error
        return dict(state.telecallers)

    monkeypatch.setattr(vc, "count_ready_telecallers", fake_ready)

    async def fake_dispatch(now=None):
        state.dispatched.append(now)
        return 0

    from app.services import voice_campaign_dispatcher
    monkeypatch.setattr(voice_campaign_dispatcher, "dispatch_once", fake_dispatch)
    state.client = TestClient(app)
    return state


def _wav(seconds: float = 1.0, rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(1)
        w.setframerate(rate)
        w.writeframes(b"\x80" * int(rate * seconds))
    return buf.getvalue()


def _create(env, contacts, **over):
    body = {"name": "New year offer", "audio_url": GOOD_AUDIO, "contacts": contacts}
    body.update(over)
    return env.client.post("/vc/", json=body)


# ── config, preview, create ───────────────────────────────────────────────────

def test_config_shape(env):
    body = env.client.get("/vc/config").json()
    assert body == {"enabled": True, "caller_id": "917948568665", "at_a_time": 4, "calling_hours": "9 am to 9 pm",
                    "telecallers": {"with_mobile": 3, "free_now": 2, "free_names": ["Lakshmi", "Priya"]}}
    env.config = BulkCallsConfig(False, None, 2000)
    assert env.client.get("/vc/config").json()["enabled"] is False


def test_create_refused_when_switched_off(env):
    env.config = BulkCallsConfig(False, None, 2000)
    res = _create(env, [{"phone": "9840011223"}])
    assert res.status_code == 403
    assert env.db.tables[CAMPAIGNS] == []


def test_caller_id_comes_from_config_not_body(env):
    res = _create(env, [{"phone": "9840011223"}], caller_id="911111111111")
    assert res.status_code == 200
    assert env.db.tables[CAMPAIGNS][0]["caller_id"] == "917948568665"


@pytest.mark.parametrize("url", [
    f"{HOST}/{OTHER}/{'a1' * 16}.wav",                        # another client's folder
    f"https://evil.example.com/{TENANT}/{'a1' * 16}.wav",     # another host
    f"{HOST}/{TENANT}/../{OTHER}/{'a1' * 16}.wav",            # path trick
    f"{HOST}/{TENANT}/notes.txt",                             # not a file we saved
])
def test_audio_url_must_be_own_folder(env, url):
    res = _create(env, [{"phone": "9840011223"}], audio_url=url)
    assert res.status_code == 400
    assert env.db.tables[CAMPAIGNS] == []


def test_phones_normalized_deduped_and_invalid_counted(env):
    contacts = [{"phone": "+91 98400 11223", "name": "Lakshmi"}, {"phone": "9840011223"},
                {"phone": "919840011223"}, {"phone": "12"}, {"phone": "abc"}, {"phone": "9789044556"}]
    res = _create(env, contacts)
    assert res.status_code == 200
    body = res.json()
    assert (body["total_count"], body["skipped_invalid"], body["skipped_do_not_call"]) == (2, 2, 0)
    assert body["estimate_minutes"] == 1
    calls = env.db.tables[CALLS]
    assert [c["phone"] for c in calls] == ["919840011223", "919789044556"]
    assert all(c["status"] == "queued" and c["tenant_id"] == TENANT for c in calls)
    assert env.db.tables[CAMPAIGNS][0]["status"] == "draft"
    assert env.db.tables[CAMPAIGNS][0]["total_count"] == 2


def test_do_not_call_and_opted_out_skipped_and_leads_matched(env):
    karthik = _lead("+919789044556", "Karthik", call_status="dnc")
    meena = _lead("919952077889", "Meena", opted_out=True)
    lakshmi = _lead("+919840011223", "Lakshmi")
    other_tenants_dnc = _lead("919000000001", "Other", tenant=OTHER, call_status="dnc")
    env.db.tables["leads"] = [karthik, meena, lakshmi, other_tenants_dnc]
    contacts = [{"phone": "9840011223"}, {"phone": "9789044556"}, {"phone": "9952077889"}, {"phone": "9000000001"}]
    preview = env.client.post("/vc/preview", json={"contacts": contacts}).json()
    assert (preview["total"], preview["skipped_do_not_call"], preview["skipped_invalid"]) == (2, 2, 0)
    body = _create(env, contacts).json()
    assert body["total_count"] == 2 and body["skipped_do_not_call"] == 2
    by_phone = {c["phone"]: c for c in env.db.tables[CALLS]}
    assert by_phone["919840011223"]["lead_id"] == lakshmi["id"]
    assert by_phone["919840011223"]["name"] == "Lakshmi"
    assert by_phone["919000000001"]["lead_id"] is None   # another client's lead is not matched


def test_group_audience_counts_people_who_said_stop(env, monkeypatch):
    lead = _lead("+919840011223", "Lakshmi", call_status="dnc")
    env.db.tables["leads"] = [lead]
    people = [{"lead_id": lead["id"], "phone": "+919840011223", "name": "Lakshmi"},
              {"lead_id": "x", "phone": "+919789044556", "name": "Karthik"}]
    monkeypatch.setattr(vc.reach_audience, "resolve_group",
                        lambda db, ctx, gid, **k: {"people": people, "stopped": 3})
    gid = str(uuid.uuid4())
    body = env.client.post("/vc/preview", json={"group_id": gid}).json()
    assert (body["total"], body["skipped_do_not_call"]) == (1, 4)   # 3 said stop + 1 do-not-call


def test_group_not_found_is_404_and_bad_input_is_400(env, monkeypatch):
    def missing(db, ctx, gid, **k):
        raise reach_audience.GroupNotFound(gid)

    monkeypatch.setattr(vc.reach_audience, "resolve_group", missing)
    assert env.client.post("/vc/preview", json={"group_id": str(uuid.uuid4())}).status_code == 404
    assert env.client.post("/vc/preview", json={"group_id": "nope"}).status_code == 404
    assert env.client.post("/vc/preview", json={}).status_code == 400
    both = {"group_id": str(uuid.uuid4()), "contacts": [{"phone": "9840011223"}]}
    assert env.client.post("/vc/preview", json=both).status_code == 400


def test_nobody_left_and_too_many_are_400(env):
    assert _create(env, [{"phone": "abc"}]).status_code == 400
    assert _create(env, []).status_code == 400
    too_many = [{"phone": str(9000000000 + i)} for i in range(5001)]
    assert _create(env, too_many).status_code == 400
    assert env.db.tables[CAMPAIGNS] == []


def test_call_rows_inserted_in_chunks_of_500(env):
    contacts = [{"phone": str(9000000000 + i)} for i in range(1200)]
    res = _create(env, contacts)
    assert res.status_code == 200 and res.json()["total_count"] == 1200
    assert [n for t, n in env.db.inserts if t == CALLS] == [500, 500, 200]


# ── start, stop, read ─────────────────────────────────────────────────────────

def test_other_tenants_campaign_is_404_everywhere(env):
    theirs = _campaign(tenant=OTHER, status="draft")
    env.db.tables[CAMPAIGNS] = [theirs]
    cid = theirs["id"]
    assert env.client.get(f"/vc/{cid}").status_code == 404
    assert env.client.post(f"/vc/{cid}/start").status_code == 404
    assert env.client.post(f"/vc/{cid}/stop").status_code == 404
    assert env.client.post(f"/vc/{cid}/call-no-answers-again").status_code == 404
    assert env.client.get("/vc/not-a-uuid").status_code == 404
    assert env.db.tables[CAMPAIGNS][0]["status"] == "draft"
    assert env.client.get("/vc/").json() == {"campaigns": []}


def test_start_only_from_draft(env):
    draft, running = _campaign(status="draft"), _campaign(status="running")
    env.db.tables[CAMPAIGNS] = [draft, running]
    res = env.client.post(f"/vc/{draft['id']}/start")
    assert res.status_code == 200 and res.json() == {"id": draft["id"], "status": "running"}
    assert env.db.tables[CAMPAIGNS][0]["status"] == "running" and env.db.tables[CAMPAIGNS][0]["started_at"]
    assert len(env.dispatched) == 1
    assert env.client.post(f"/vc/{draft['id']}/start").status_code == 409   # second press
    assert env.client.post(f"/vc/{running['id']}/start").status_code == 409
    assert len(env.dispatched) == 1


def test_start_refused_when_switched_off_and_survives_dispatch_failure(env, monkeypatch):
    draft = _campaign(status="draft")
    env.db.tables[CAMPAIGNS] = [draft]
    env.config = BulkCallsConfig(False, None, 2000)
    assert env.client.post(f"/vc/{draft['id']}/start").status_code == 403
    assert env.db.tables[CAMPAIGNS][0]["status"] == "draft"
    env.config = BulkCallsConfig(True, "917948568665", 2000)
    from app.services import voice_campaign_dispatcher

    async def boom(now=None):
        raise RuntimeError("piopiy down")

    monkeypatch.setattr(voice_campaign_dispatcher, "dispatch_once", boom)
    assert env.client.post(f"/vc/{draft['id']}/start").json()["status"] == "running"


def test_stop_cancels_queued_but_not_dialing(env):
    camp = _campaign(status="running")
    env.db.tables[CAMPAIGNS] = [camp]
    env.db.tables[CALLS] = [_call(camp["id"], "919840011223", "queued"), _call(camp["id"], "919789044556", "dialing"),
                            _call(camp["id"], "919952077889", "done", "interested")]
    res = env.client.post(f"/vc/{camp['id']}/stop")
    assert res.json() == {"id": camp["id"], "status": "stopped"}
    row = env.db.tables[CAMPAIGNS][0]
    assert row["stop_reason"] == "client" and row["finished_at"]
    assert [c["status"] for c in env.db.tables[CALLS]] == ["cancelled", "dialing", "done"]
    assert env.client.post(f"/vc/{camp['id']}/stop").status_code == 409


def test_stop_works_on_draft_and_refuses_done(env):
    draft, done = _campaign(status="draft"), _campaign(status="done")
    env.db.tables[CAMPAIGNS] = [draft, done]
    assert env.client.post(f"/vc/{draft['id']}/stop").json()["status"] == "stopped"
    assert env.client.post(f"/vc/{done['id']}/stop").status_code == 409


def _seed_counts(env):
    camp = _campaign(status="running", total_count=7)
    env.db.tables[CAMPAIGNS] = [camp, _campaign(tenant=OTHER, name="Other")]
    cid = camp["id"]
    statuses = [("queued", None), ("queued", None), ("dialing", None), ("cancelled", None), ("done", "interested"),
                ("done", "not_interested"), ("done", "no_answer")]
    env.db.tables[CALLS] = [_call(cid, f"9198000000{i:02d}", s, r, name=f"P{i}") for i, (s, r) in enumerate(statuses)]
    env.db.tables[CALLS].append(_call(str(uuid.uuid4()), "919800000099", "done", "interested", tenant=OTHER))
    return cid


def test_counts_in_list_and_detail(env):
    cid = _seed_counts(env)
    want = {"queued": 2, "dialing": 1, "interested": 1, "not_interested": 1, "no_answer": 1, "cancelled": 1,
            "talked_live": 0, "connect_missed": 0}
    listed = env.client.get("/vc/").json()["campaigns"]
    assert len(listed) == 1 and listed[0]["id"] == cid and listed[0]["counts"] == want
    detail = env.client.get(f"/vc/{cid}").json()
    assert detail["campaign"]["counts"] == want and detail["total_calls"] == 7 and len(detail["calls"]) == 7
    assert set(detail["calls"][0]) == {"id", "name", "phone", "status", "result", "ended_at",
                                       "connect_status", "connect_caller_name"}
    assert set(detail["campaign"]) == {"id", "name", "status", "stop_reason", "total_count", "audio_seconds",
                                       "caller_id", "created_at", "started_at", "finished_at", "on_interested",
                                       "counts"}


def test_detail_paging_and_result_filter(env):
    cid = _seed_counts(env)
    page = env.client.get(f"/vc/{cid}?limit=3&offset=2").json()
    assert len(page["calls"]) == 3 and page["total_calls"] == 7
    only = env.client.get(f"/vc/{cid}?result=interested").json()
    assert only["total_calls"] == 1 and only["calls"][0]["result"] == "interested"
    assert env.client.get(f"/vc/{cid}?result=maybe").status_code == 400
    assert env.client.get(f"/vc/{cid}?limit=500").status_code == 422


# ── the recording ─────────────────────────────────────────────────────────────

def _upload(env, name, data, ctype):
    return env.client.post("/vc/audio", files={"file": (name, data, ctype)})


def test_wav_length_computed_and_stored_under_tenant_folder(env):
    res = _upload(env, "offer.wav", _wav(1.0), "audio/wav")
    assert res.status_code == 200
    body = res.json()
    assert body["audio_seconds"] == 1 and body["file_name"] == "offer.wav"
    assert body["audio_url"].startswith(f"{HOST}/{TENANT}/") and body["audio_url"].endswith(".wav")
    assert env.db.uploads[0][0] == "voice-campaign-audio" and env.db.uploads[0][1].startswith(f"{TENANT}/")
    assert _create(env, [{"phone": "9840011223"}], audio_url=body["audio_url"]).status_code == 200


def test_mp3_has_unknown_length(env):
    res = _upload(env, "offer.mp3", b"ID3" + b"\x00" * 200, "audio/mpeg")
    assert res.status_code == 200 and res.json()["audio_seconds"] is None


@pytest.mark.parametrize("name,data,ctype", [
    ("notes.wav", b"this is only text", "audio/wav"),            # text file named .wav
    ("offer.ogg", b"OggS", "audio/ogg"),                          # wrong kind
    ("offer.wav", _wav(), "text/plain"),                          # extension and type disagree
    ("offer.wav", b"", "audio/wav"),                              # empty
    ("offer.wav", _wav(121), "audio/wav"),                        # too long
    ("big.mp3", b"ID3" + b"\x00" * (5 * 1024 * 1024), "audio/mpeg"),  # over 5 MB
])
def test_bad_recordings_refused(env, name, data, ctype):
    res = _upload(env, name, data, ctype)
    assert res.status_code == 400 and isinstance(res.json()["detail"], str)
    assert env.db.uploads == []


# ── call the people who did not answer again ──────────────────────────────────

def test_again_copies_only_no_answer_people(env):
    camp = _campaign(status="done", name="New year offer", audio_seconds=20)
    env.db.tables[CAMPAIGNS] = [camp]
    cid = camp["id"]
    env.db.tables[CALLS] = [
        _call(cid, "919840011223", "done", "no_answer", name="Lakshmi"),
        _call(cid, "919789044556", "done", "no_answer", name="Karthik"),
        _call(cid, "919952077889", "done", "interested"),
        _call(cid, "919900000001", "done", "not_interested"),
        _call(cid, "919900000002", "cancelled"),
    ]
    env.db.tables["leads"] = [_lead("+919789044556", "Karthik", call_status="dnc")]   # asked to stop since
    res = env.client.post(f"/vc/{cid}/call-no-answers-again")
    assert res.status_code == 200
    body = res.json()
    assert body["total_count"] == 1 and body["skipped_do_not_call"] == 1 and body["id"] != cid
    new = [c for c in env.db.tables[CAMPAIGNS] if c["id"] == body["id"]][0]
    assert new["name"] == "New year offer (again)" and new["status"] == "draft"
    assert new["audio_url"] == GOOD_AUDIO and new["audio_seconds"] == 20 and new["caller_id"] == "917948568665"
    fresh = [c for c in env.db.tables[CALLS] if c["campaign_id"] == body["id"]]
    assert [(c["phone"], c["status"]) for c in fresh] == [("919840011223", "queued")]


def test_again_refusals(env):
    running, stopped = _campaign(status="running"), _campaign(status="stopped")
    env.db.tables[CAMPAIGNS] = [running, stopped]
    env.db.tables[CALLS] = [_call(stopped["id"], "919840011223", "done", "interested")]
    assert env.client.post(f"/vc/{running['id']}/call-no-answers-again").status_code == 409
    assert env.client.post(f"/vc/{stopped['id']}/call-no-answers-again").status_code == 400


def test_again_name_is_capped_at_120(env):
    camp = _campaign(status="done", name="N" * 120)
    env.db.tables[CAMPAIGNS] = [camp]
    env.db.tables[CALLS] = [_call(camp["id"], "919840011223", "done", "no_answer")]
    body = env.client.post(f"/vc/{camp['id']}/call-no-answers-again").json()
    new = [c for c in env.db.tables[CAMPAIGNS] if c["id"] == body["id"]][0]
    assert len(new["name"]) == 120 and new["name"].endswith(" (again)")


def test_text_file_named_mp3_is_refused_and_a_bare_sound_frame_is_accepted(env):
    assert _upload(env, "offer.mp3", b"hello, I am not sound", "audio/mpeg").status_code == 400
    assert env.db.uploads == []
    assert _upload(env, "offer.mp3", b"\xff\xfb\x90\x00" + b"\x00" * 200, "audio/mpeg").status_code == 200


# ── review fixes: who must never be phoned, and what a client may upload ──────────────────────────

def test_every_do_not_call_flag_blocks_even_on_a_deleted_lead(env):
    """Regression: leads.do_not_call (what telecalling checks) was ignored, and a deleted lead's
    'do not call me' was forgotten with the lead."""
    env.db.tables["leads"] = [
        _lead("+919840011223", "Flag", do_not_call=True),
        _lead("+919789044556", "Deleted but said stop", call_status="dnc", deleted_at="2026-11-20T00:00:00+00:00"),
        _lead("+919952077889", "Deleted, never said stop", deleted_at="2026-11-20T00:00:00+00:00"),
        _lead("9000000001", "Saved as ten digits", opted_out=True),
    ]
    contacts = [{"phone": p} for p in ("9840011223", "9789044556", "9952077889", "9000000001")]
    body = _create(env, contacts).json()
    assert (body["total_count"], body["skipped_do_not_call"]) == (1, 3)
    only = env.db.tables[CALLS][0]
    assert only["phone"] == "919952077889" and only["lead_id"] is None  # a deleted lead is not matched


@pytest.mark.parametrize("phone", ["2125551234", "12125551234", "+44 7911 123456", "914428001234"])
def test_only_indian_mobiles_can_be_phoned(env, phone):
    """One Piopiy account pays for every call: '2125551234' must not be dialled as Morocco (+212)."""
    body = env.client.post("/vc/preview", json={"contacts": [{"phone": phone}, {"phone": "9840011223"}]}).json()
    assert (body["total"], body["skipped_invalid"]) == (1, 1)


def test_upload_refused_when_bulk_calls_is_switched_off(env):
    env.config = BulkCallsConfig(False, None, 2000)
    assert _upload(env, "offer.wav", _wav(1.0), "audio/wav").status_code == 403
    assert env.db.uploads == []


def test_audio_address_with_a_trailing_newline_is_refused(env):
    assert _create(env, [{"phone": "9840011223"}], audio_url=GOOD_AUDIO + "\n").status_code == 400


def test_groups_list_is_slim_and_needs_only_bulk_calls(env, monkeypatch):
    """A Bulk-Calls-only staff member can pick a saved group: names and sizes only, no rules, makers or spend."""
    from app.routes import customer_groups
    seen = {}

    def fake_list(ctx):
        seen["ctx"] = ctx
        return [{"id": "g1", "name": "Hot leads", "kind": "rule", "rule": {"min_spend": 5000}, "made_by": "Asha",
                 "used_by": ["Reach"], "member_count": 42, "stop_count": 3}]

    monkeypatch.setattr(customer_groups, "list_groups", fake_list)
    r = env.client.get("/vc/groups")
    assert r.status_code == 200
    assert r.json() == [{"id": "g1", "name": "Hot leads", "member_count": 42}]
    assert seen["ctx"]["tenant_id"] == TENANT


# ── live connect: what a press of 1 does ──────────────────────────────────────

NO_MOBILE = "Add a mobile number for at least one telecaller to use live connect."


def test_create_defaults_to_callback_and_never_counts_telecallers(env):
    env.telecaller_error = AssertionError("must not be asked for a callback campaign")
    assert _create(env, [{"phone": "9840011223"}]).status_code == 200
    assert env.db.tables[CAMPAIGNS][0]["on_interested"] == "callback"


def test_create_connect_is_saved(env):
    assert _create(env, [{"phone": "9840011223"}], on_interested="connect").status_code == 200
    assert env.db.tables[CAMPAIGNS][0]["on_interested"] == "connect"


def test_create_connect_refused_when_no_telecaller_has_a_mobile(env):
    env.telecallers = {"with_mobile": 0, "free_now": 0, "free_names": []}
    res = _create(env, [{"phone": "9840011223"}], on_interested="connect")
    assert res.status_code == 400 and res.json()["detail"] == NO_MOBILE
    assert env.db.tables[CAMPAIGNS] == [] and env.db.tables[CALLS] == []


def test_create_unknown_on_interested_is_422(env):
    assert _create(env, [{"phone": "9840011223"}], on_interested="whatsapp").status_code == 422
    assert env.db.tables[CAMPAIGNS] == []


def test_summary_on_interested_reads_callback_when_the_row_has_none(env):
    old, new = _campaign(status="done"), _campaign(status="done", on_interested="connect")
    env.db.tables[CAMPAIGNS] = [old, new]
    listed = {c["id"]: c["on_interested"] for c in env.client.get("/vc/").json()["campaigns"]}
    assert listed == {old["id"]: "callback", new["id"]: "connect"}
    assert env.client.get(f"/vc/{old['id']}").json()["campaign"]["on_interested"] == "callback"
    assert env.client.get(f"/vc/{new['id']}").json()["campaign"]["on_interested"] == "connect"


def _seed_connect(env):
    camp = _campaign(status="done", on_interested="connect")
    other = _campaign(status="done", on_interested="connect", name="Other offer")
    env.db.tables[CAMPAIGNS] = [camp, other, _campaign(tenant=OTHER, status="done")]
    lakshmi = str(uuid.uuid4())
    env.db.tables["callers"] = [{"id": lakshmi, "name": "Lakshmi", "tenant_id": TENANT},
                                {"id": "other-c", "name": "Stranger", "tenant_id": OTHER}]
    cid = camp["id"]
    env.db.tables[CALLS] = [
        _call(cid, "919840011223", "done", "interested", connect_status="answered", connect_caller_id=lakshmi),
        _call(cid, "919840011224", "done", "interested", connect_status="answered", connect_caller_id=lakshmi),
        _call(cid, "919840011225", "done", "interested", connect_status="missed", connect_caller_id=lakshmi),
        _call(cid, "919840011226", "done", "interested", connect_status="none_free"),
        _call(cid, "919840011227", "done", "interested", connect_status="ringing", connect_caller_id=lakshmi),
        _call(cid, "919840011228", "done", "no_answer"),
        _call(other["id"], "919840011229", "done", "interested", connect_status="answered"),
        _call(str(uuid.uuid4()), "919840011230", "done", "interested", tenant=OTHER, connect_status="answered"),
    ]
    return cid, other["id"], lakshmi


def test_counts_talked_live_and_connect_missed_with_one_extra_rpc(env):
    cid, other_id, _ = _seed_connect(env)
    listed = {c["id"]: c["counts"] for c in env.client.get("/vc/").json()["campaigns"]}
    assert (listed[cid]["talked_live"], listed[cid]["connect_missed"]) == (2, 2)
    assert (listed[other_id]["talked_live"], listed[other_id]["connect_missed"]) == (1, 0)
    assert env.db.rpc_calls == ["voice_campaign_connect_counts"]   # once for the whole page, not per campaign
    detail = env.client.get(f"/vc/{cid}").json()["campaign"]["counts"]
    assert (detail["talked_live"], detail["connect_missed"]) == (2, 2)


def test_connect_counts_failure_gives_zeros_and_a_warning(env, caplog):
    cid, _, _ = _seed_connect(env)
    env.db.fail_connect_counts = True
    with caplog.at_level("WARNING"):
        res = env.client.get(f"/vc/{cid}")
    assert res.status_code == 200
    counts = res.json()["campaign"]["counts"]
    assert (counts["talked_live"], counts["connect_missed"]) == (0, 0) and counts["interested"] == 5
    assert any(r.levelname == "WARNING" for r in caplog.records)
    assert env.client.get("/vc/").status_code == 200


def test_detail_rows_carry_connect_status_and_telecaller_name(env):
    cid, _, _ = _seed_connect(env)
    calls = {c["phone"]: c for c in env.client.get(f"/vc/{cid}?limit=200").json()["calls"]}
    assert (calls["919840011223"]["connect_status"], calls["919840011223"]["connect_caller_name"]) == ("answered", "Lakshmi")
    assert (calls["919840011226"]["connect_status"], calls["919840011226"]["connect_caller_name"]) == ("none_free", None)
    assert (calls["919840011228"]["connect_status"], calls["919840011228"]["connect_caller_name"]) == (None, None)


def test_detail_looks_up_names_once_and_skips_the_query_when_nobody_was_connected(env, monkeypatch):
    cid, _, lakshmi = _seed_connect(env)
    seen = []
    real = FakeDB.table

    def spy(self, name):
        if name == "callers":
            seen.append(name)
        return real(self, name)

    monkeypatch.setattr(FakeDB, "table", spy)
    env.client.get(f"/vc/{cid}?limit=200")
    assert seen == ["callers"]
    plain = _campaign()
    env.db.tables[CAMPAIGNS].append(plain)
    env.db.tables[CALLS].append(_call(plain["id"], "919840011299", "done", "no_answer"))
    seen.clear()
    assert env.client.get(f"/vc/{plain['id']}").status_code == 200
    assert seen == []


def test_config_telecallers_falls_back_to_zeros_with_a_warning(env, caplog):
    env.telecaller_error = RuntimeError("db down")
    with caplog.at_level("WARNING"):
        res = env.client.get("/vc/config")
    assert res.status_code == 200
    assert res.json()["telecallers"] == {"with_mobile": 0, "free_now": 0, "free_names": []}
    assert any(r.levelname == "WARNING" for r in caplog.records)


def _again_setup(env, **camp_over):
    camp = _campaign(status="done", **camp_over)
    env.db.tables[CAMPAIGNS] = [camp]
    env.db.tables[CALLS] = [_call(camp["id"], "919840011223", "done", "no_answer", name="Lakshmi")]
    return camp["id"]


def test_again_copies_on_interested(env):
    cid = _again_setup(env, on_interested="connect")
    body = env.client.post(f"/vc/{cid}/call-no-answers-again").json()
    new = [c for c in env.db.tables[CAMPAIGNS] if c["id"] == body["id"]][0]
    assert new["on_interested"] == "connect"
    cid = _again_setup(env)   # an old campaign with no such column value
    body = env.client.post(f"/vc/{cid}/call-no-answers-again").json()
    new = [c for c in env.db.tables[CAMPAIGNS] if c["id"] == body["id"]][0]
    assert new["on_interested"] == "callback"


def test_again_on_a_connect_campaign_falls_back_to_call_back_when_no_telecaller_has_a_mobile(env):
    # The choice is not shown on "call again", so a refusal would leave the user stuck. Every telecaller
    # mobile was removed since: same as "nobody is free", the people who press 1 get a call-back.
    cid = _again_setup(env, on_interested="connect")
    env.telecallers = {"with_mobile": 0, "free_now": 0, "free_names": []}
    res = env.client.post(f"/vc/{cid}/call-no-answers-again")
    assert res.status_code == 200
    new = [c for c in env.db.tables[CAMPAIGNS] if c["id"] == res.json()["id"]][0]
    assert new["on_interested"] == "callback"
