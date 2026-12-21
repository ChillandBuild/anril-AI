"""Selfies: printed time, our private storage, the client's own Google Drive, and deleting old ones."""
import base64
import io
import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from PIL import Image

from app.staff_attendance import clock, db, drive, selfies, stamp
from tests.staff_attendance import pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer (ATTENDANCE_TEST_DATABASE_URL)")
NOW = clock.unix_at("2026-11-23", "09:20")


def jpeg(width=480, height=640, colour="white") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(out, "JPEG")
    return out.getvalue()


class Store:
    def __init__(self):
        self.files, self.down = {}, False

    def _check(self):
        if self.down:
            raise RuntimeError("storage is down")

    def upload(self, path, data, _options):
        self._check()
        self.files[path] = data

    def download(self, path):
        self._check()
        return self.files[path]

    def remove(self, paths):
        self._check()
        for p in paths:
            self.files.pop(p, None)


class Google:
    """A small Google: folders and files by id. refuse = company keys it answers 403 / invalid_grant for."""
    def __init__(self):
        self.made, self.files, self.gone, self.full, self.revoked, self.n = [], {}, set(), set(), set(), 0

    def __call__(self, method, url, headers=None, data=None, json=None, content=None):
        ok = lambda body, code=200: httpx.Response(code, json=body)  # noqa: E731
        if url == drive.TOKEN:
            if data["grant_type"] == "authorization_code":
                mail = base64.urlsafe_b64encode(b'{"email": "owner@gmail.com"}').decode().rstrip("=")
                return ok({"refresh_token": "key-of-" + data["code"], "id_token": f"x.{mail}.y"}) if data["code"] != "no" else ok({}, 400)
            if data["refresh_token"] in self.revoked:
                return ok({"error": "invalid_grant"}, 400)
            return ok({"access_token": "access-" + data["refresh_token"]})
        who = headers["Authorization"].removeprefix("Bearer access-key-of-")
        self.n += 1
        new = f"{who}-{self.n}"
        if json:
            if (json.get("parents") or [""])[0] in self.gone:
                return ok({}, 404)
            self.made.append((who, json["name"], (json.get("parents") or [None])[0]))
            return ok({"id": new})
        if content:
            about = loads(content.split(b"\r\n\r\n")[1].split(b"\r\n--")[0])
            if about["parents"][0] in self.gone:
                return ok({}, 404)
            if who in self.full:
                return ok({}, 403)
            self.files[new] = about | {"bytes": content.split(b"image/jpeg\r\n\r\n")[1].rsplit(b"\r\n--", 1)[0]}
            return ok({"id": new})
        file_id = urlparse(url).path.rsplit("/", 1)[1]
        if method == "DELETE":
            return httpx.Response(204 if self.files.pop(file_id, None) else 404)
        return httpx.Response(200, content=self.files[file_id]["bytes"]) if file_id in self.files else httpx.Response(404)


loads = json.loads


@pytest.fixture
def world(monkeypatch):
    pgtest.empty()
    store, google = Store(), Google()
    monkeypatch.setattr(clock, "now", lambda: NOW)
    monkeypatch.setattr(selfies, "_store", lambda: store)
    monkeypatch.setattr(drive, "_http", google)
    monkeypatch.setattr(drive, "_access", {})
    monkeypatch.setattr(drive.settings, "attendance_google_client_id", "id")
    monkeypatch.setattr(drive.settings, "attendance_google_client_secret", "secret")
    monkeypatch.setattr(drive.settings, "supabase_service_key", "server-key")
    return store, google


def company(n=1, connect=True):
    cid = db.add_company(f"tenant-{n}", f"Company {n}", f"number-{n}")
    office = db.add_branch(cid, {"name": "Main office", "lat": 11.0, "lng": 77.0})
    db.add_staff(cid, {"name": "Arun", "phone": f"91980000000{n}", "branch_id": office})
    sid = db.staff_list(cid)[0]["id"]
    if connect:
        state = parse_qs(urlparse(drive.auth_url(cid, "u1")).query)["state"][0]
        assert drive.finish_connect(cid, "u1", f"c{n}", state) == "owner@gmail.com"
    return cid, sid


def mark(cid, sid, at=NOW, kind="in", **over):
    c, s = db.company_by_id(cid), db.staff_by_id(cid, sid)
    path = selfies.save(c, s, kind, at, b"photo-%d" % at)
    return db.add_mark(cid, {"staff_id": sid, "kind": kind, "shift_day": clock.ist(at)["day"], "at": at, "selfie_file": path,
                             "status": "On time", "distance_m": 15, "accuracy_m": 12, "lat": 11.0, "lng": 77.0, **over})


# ---------- the printed time ----------

def test_the_time_is_printed_bottom_right():
    lines = ["23 Nov 2026 09:20 AM IN", "Main office"]
    out = Image.open(io.BytesIO(stamp.stamp_jpeg(jpeg(), lines)))
    assert out.size == (480, 640) and out.format == "JPEG"
    dark = sum(sum(out.getpixel((x, y))) < 300 for x in range(300, 460) for y in range(580, 625))
    assert dark > 1000  # the box
    assert out.getpixel((20, 20)) == (255, 255, 255)
    assert Image.open(io.BytesIO(stamp.stamp_jpeg(jpeg(60, 80), ["A very long office name that can not fit"]))).size == (60, 80)


def test_what_can_be_printed():
    assert stamp.printable("சென்னை Office  1") == "Office 1" and stamp.printable(None) == ""
    assert stamp.stamp_jpeg(jpeg(), ["", "தமிழ்"])  # nothing to print is fine


@pytest.mark.parametrize("photo", [b"", b"\xff\xd8\xff\xe0 not a photo", jpeg()[:200]])
def test_a_broken_photo_raises(photo):
    with pytest.raises(Exception):
        stamp.stamp_jpeg(photo, ["x"])


def test_a_huge_or_another_kind_of_picture_is_refused(monkeypatch):
    out = io.BytesIO()
    Image.new("RGB", (10, 10)).save(out, "PNG")
    with pytest.raises(Exception):
        stamp.stamp_jpeg(out.getvalue(), ["x"])
    monkeypatch.setattr(stamp, "MAX_PIXELS", 100)
    with pytest.raises(ValueError):
        stamp.stamp_jpeg(jpeg(), ["x"])


# ---------- our storage ----------

def test_saved_and_read_back(world):
    store, _ = world
    cid, sid = company(connect=False)
    m = db.mark(cid, mark(cid, sid))
    assert m["selfie_file"] == f"{cid}/{NOW}-{sid}-in.jpg"
    assert selfies.load(db.company_by_id(cid), m) == b"photo-%d" % NOW
    store.down = True
    assert selfies.load(db.company_by_id(cid), m) is None
    assert selfies.save(db.company_by_id(cid), db.staff_by_id(cid, sid), "in", NOW, b"x") is None  # attendance goes on


# ---------- connecting the client's Drive ----------

def test_the_key_is_sealed_and_only_for_this_company(world):
    cid, _ = company()
    c = db.company_by_id(cid)
    assert c["drive_email"] == "owner@gmail.com" and "key-of" not in c["drive_refresh_token"]
    with pytest.raises(drive.DriveError):  # copied into another company's row it opens nothing
        drive._access_token({**c, "id": cid + 1})


def test_the_connect_link_is_for_one_person_one_company_ten_minutes(world, monkeypatch):
    cid, _ = company(connect=False)
    state = parse_qs(urlparse(drive.auth_url(cid, "u1")).query)["state"][0]
    for c, user, s in ((cid + 1, "u1", state), (cid, "u2", state), (cid, "u1", state[:-3] + "abc"), (cid, "u1", "")):
        with pytest.raises(drive.DriveError):
            drive.finish_connect(c, user, "c1", s)
    with pytest.raises(drive.DriveError):  # Google said no
        drive.finish_connect(cid, "u1", "no", state)
    monkeypatch.setattr(clock, "now", lambda: NOW + 601)
    with pytest.raises(drive.DriveError):
        drive.finish_connect(cid, "u1", "c1", state)
    assert db.company_by_id(cid)["drive_refresh_token"] is None


# ---------- moving them ----------

def test_moved_to_a_folder_per_person_and_month(world):
    store, google = world
    cid, sid = company()
    ids = [mark(cid, sid), mark(cid, sid, NOW + 3600, "out"), mark(cid, sid, NOW + 30 * 86400, review="rejected")]
    selfies.move_to_drive()
    assert store.files == {} and [n for _, n, _ in google.made] == ["Attendance selfies", "Arun (98000 00001)", "2026-11", "2026-12"]
    first = google.files[db.mark(cid, ids[0])["drive_file_id"]]
    assert first["name"] == "2026-11-23 09-20 AM IN.jpg" and first["bytes"] == b"photo-%d" % NOW
    assert first["description"] == "Arun · IN · 23 Nov 2026 09:20 AM · Main office · 15 m from office, GPS ±12 m · Status: On time · Flags: none"
    assert google.files[db.mark(cid, ids[2])["drive_file_id"]]["name"].endswith("IN (refused).jpg")
    assert selfies.load(db.company_by_id(cid), db.mark(cid, ids[0])) == b"photo-%d" % NOW


def test_one_clients_full_drive_does_not_hold_up_the_others(world):
    store, google = world
    (a, sa), (b, sb) = company(1), company(2)
    for i in range(25):
        mark(a, sa, NOW + i)
    late = mark(b, sb, NOW + 100)
    google.full.add("c1")
    selfies.move_to_drive()
    assert db.mark(b, late)["drive_file_id"] and len(store.files) == 25
    google.full.clear()
    selfies.move_to_drive()
    selfies.move_to_drive()
    assert store.files == {}


def test_a_folder_deleted_in_drive_is_made_again(world):
    store, google = world
    cid, sid = company()
    mark(cid, sid)
    selfies.move_to_drive()
    for name in ("2026-11", "Arun (98000 00001)", "Attendance selfies"):
        c, s = db.company_by_id(cid), db.staff_by_id(cid, sid)
        google.gone.add({"2026-11": db.staff_month_folder(cid, sid, "2026-11"), "Attendance selfies": c["drive_root_id"]}.get(name, s["drive_folder_id"]))
    mark(cid, sid, NOW + 3600, "out")
    for _ in range(4):  # one level a minute
        selfies.move_to_drive()
    assert store.files == {} and len(google.made) == 6


def test_access_removed_in_google_disconnects_and_keeps_the_photos(world):
    store, google = world
    cid, sid = company()
    mark(cid, sid)
    google.revoked.add("key-of-c1")
    selfies.move_to_drive()
    assert db.company_by_id(cid)["drive_refresh_token"] is None and len(store.files) == 1


# ---------- deleting old ones ----------

def test_old_selfies_go_the_records_stay(world):
    store, google = world
    cid, sid = company()
    db.save_settings(cid, {"keep_selfie_days": 90})
    old = mark(cid, sid, NOW - 100 * 86400)
    selfies.move_to_drive()
    mine, new = mark(cid, sid, NOW - 95 * 86400), mark(cid, sid)
    selfies.delete_old(NOW)
    assert [db.mark(cid, m)["selfie_deleted"] for m in (old, mine, new)] == [1, 1, 0]
    assert google.files == {} and len(store.files) == 1 and db.mark(cid, old)["at"]
    assert selfies.load(db.company_by_id(cid), db.mark(cid, old)) is None


def test_kept_for_ever_and_a_paused_company_waits(world):
    store, _ = world
    (a, sa), (b, sb) = company(1), company(2)
    db.save_settings(a, {"keep_selfie_days": 0})
    mark(a, sa, NOW - 900 * 86400)
    mark(b, sb, NOW - 900 * 86400)
    db.set_company(b, {"status": "suspended"})
    selfies.delete_old(NOW)
    selfies.move_to_drive()
    assert len(store.files) == 1 and list(store.files)[0].startswith(f"{b}/")
