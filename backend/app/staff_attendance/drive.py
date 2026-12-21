"""Google Drive: a client's selfies are kept in THEIR OWN Drive, in "Attendance selfies" > "Arun (98000 00001)" > "2026-11".

We ask Google only for "drive.file": the files this feature makes itself, nothing else in their Drive. The key Google gives
us is stored sealed (tokens.py). Needs ATTENDANCE_GOOGLE_CLIENT_ID and ATTENDANCE_GOOGLE_CLIENT_SECRET on the server; without
them selfies simply stay in our own private storage (selfies.py)."""
import base64
import json
import time
from urllib.parse import quote, urlencode

import httpx

from app.config import settings
from app.staff_attendance import db, links, tokens

ROOT_FOLDER = "Attendance selfies"
SECONDS = 30
FILES = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id"
TOKEN = "https://oauth2.googleapis.com/token"

_access: dict[int, tuple[str, str, float]] = {}  # company id -> (the sealed key it was made with, access token, good until)


class DriveError(Exception):
    """The text is safe to show."""


class _FolderGone(DriveError):
    """Google answers 404 for the folder above: somebody deleted it in their Drive."""


def configured() -> bool:
    return bool(settings.attendance_google_client_id and settings.attendance_google_client_secret)


def _http(method: str, url: str, **kwargs) -> httpx.Response:  # tests replace this
    return httpx.request(method, url, timeout=SECONDS, **kwargs)


# ---------- connect ----------

def _redirect() -> str:
    return links.panel("/drive")


def _client() -> dict:
    return {"client_id": settings.attendance_google_client_id, "client_secret": settings.attendance_google_client_secret}


def auth_url(cid: int, user_id: str) -> str:
    """Google's page where the owner says yes. The state ties the answer to this company and this person."""
    state = tokens.seal({"company": cid, "user": user_id}, "drive-connect", 600)
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": settings.attendance_google_client_id, "redirect_uri": _redirect(), "response_type": "code",
        "access_type": "offline", "prompt": "consent", "state": state,
        "scope": "https://www.googleapis.com/auth/drive.file openid email"})


def finish_connect(cid: int, user_id: str, code: str, state: str) -> str:
    """Google's answer came back. → the Google account's email address."""
    if tokens.unseal(state, "drive-connect") != {"company": cid, "user": user_id}:
        raise DriveError("The connect link expired. Please try again.")
    res = _http("POST", TOKEN, data={**_client(), "code": code, "redirect_uri": _redirect(), "grant_type": "authorization_code"})
    answer = res.json()
    if not res.is_success or not answer.get("refresh_token"):
        raise DriveError("Google did not allow the connection. Please try again.")
    email = _email(answer.get("id_token"))
    db.save_settings(cid, {"drive_refresh_token": tokens.seal({"key": answer["refresh_token"]}, f"drive-{cid}"),
                           "drive_email": email, "drive_root_id": None})
    db.clear_drive_folders(cid)
    return email


def _email(id_token: str | None) -> str:
    """Straight from Google over https, so its signature needs no second check."""
    try:
        part = id_token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("email") or ""
    except (AttributeError, IndexError, ValueError):
        return ""


def disconnect(cid: int) -> None:
    db.save_settings(cid, {"drive_refresh_token": None, "drive_email": None, "drive_root_id": None})
    db.clear_drive_folders(cid)


# ---------- calls ----------

def _access_token(company: dict) -> str:
    sealed = company["drive_refresh_token"]
    known = _access.get(company["id"])
    if known and known[0] == sealed and known[2] > time.monotonic():
        return known[1]
    key = tokens.unseal(sealed, f"drive-{company['id']}")
    if not key:
        raise DriveError("the Drive key cannot be read")
    res = _http("POST", TOKEN, data={**_client(), "refresh_token": key["key"], "grant_type": "refresh_token"})
    answer = res.json()
    if not res.is_success:
        if answer.get("error") == "invalid_grant":  # they removed our access in Google: photos stay with us until reconnected
            disconnect(company["id"])
        raise DriveError(f"Google token failed: {answer.get('error') or res.status_code}")
    _access[company["id"]] = (sealed, answer["access_token"], time.monotonic() + 55 * 60)
    return answer["access_token"]


def _call(company: dict, method: str, url: str, headers: dict | None = None, **kwargs) -> httpx.Response:
    return _http(method, url, headers={**(headers or {}), "Authorization": f"Bearer {_access_token(company)}"}, **kwargs)


# ---------- folders: one deleted in Drive is forgotten, so the next try (a minute later) makes just that one again ----------

def _create_folder(company: dict, name: str, parent: str | None = None) -> str:
    res = _call(company, "POST", f"{FILES}?fields=id", json={
        "name": name, "mimeType": "application/vnd.google-apps.folder", **({"parents": [parent]} if parent else {})})
    if res.status_code == 404:
        raise _FolderGone("Drive folder failed")
    if not res.is_success:
        raise DriveError("Drive folder failed")
    return res.json()["id"]


def person_folder_name(staff: dict) -> str:
    """Name and phone, so two people with the same name never share a folder."""
    return f"{staff['name']} ({staff['phone'][-10:-5]} {staff['phone'][-5:]})"


def _root_folder(company: dict) -> str:
    if not company["drive_root_id"]:
        company["drive_root_id"] = _create_folder(company, ROOT_FOLDER)
        db.save_settings(company["id"], {"drive_root_id": company["drive_root_id"]})
    return company["drive_root_id"]


def _person_folder(company: dict, staff: dict) -> str:
    """Remembered per person, so a later name change keeps using the same folder."""
    if not staff["drive_folder_id"]:
        try:
            staff["drive_folder_id"] = _create_folder(company, person_folder_name(staff), _root_folder(company))
        except _FolderGone:
            db.clear_drive_folders(company["id"])
            db.save_settings(company["id"], {"drive_root_id": None})
            raise
        db.set_staff(company["id"], staff["id"], {"drive_folder_id": staff["drive_folder_id"]})
    return staff["drive_folder_id"]


def _month_folder(company: dict, staff: dict, month: str) -> str:
    known = db.staff_month_folder(company["id"], staff["id"], month)
    if known:
        return known
    try:
        folder = _create_folder(company, month, _person_folder(company, staff))
    except _FolderGone:
        if staff["drive_folder_id"]:
            db.forget_staff_drive_folders(company["id"], staff["id"])
        raise
    db.save_staff_month_folder(company["id"], staff["id"], month, folder)
    return folder


# ---------- files ----------

def upload(company: dict, staff: dict, photo: bytes, name: str, month: str, description: str = "") -> str:
    """→ the Drive file's id. company and staff: fresh rows (folder ids are filled in)."""
    line = "att" + tokens.new_bytes(8).hex()
    about = json.dumps({"name": name, "description": description, "parents": [_month_folder(company, staff, month)]})
    body = (f"--{line}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{about}\r\n--{line}\r\nContent-Type: image/jpeg\r\n\r\n"
            .encode() + photo + f"\r\n--{line}--".encode())
    res = _call(company, "POST", UPLOAD, {"Content-Type": f"multipart/related; boundary={line}"}, content=body)
    if res.status_code == 404:  # the month's folder was deleted
        db.forget_staff_month_folder(company["id"], staff["id"], month)
    if not res.is_success or not res.json().get("id"):
        raise DriveError("Drive upload failed")
    return res.json()["id"]


def download(company: dict, file_id: str) -> bytes | None:
    res = _call(company, "GET", f"{FILES}/{quote(file_id, safe='')}?alt=media")
    return res.content if res.is_success else None


def remove(company: dict, file_id: str) -> bool:
    res = _call(company, "DELETE", f"{FILES}/{quote(file_id, safe='')}")
    return res.is_success or res.status_code == 404
