"""Selfies: kept in our private storage bucket when they arrive, moved to the client's own Google Drive when one is connected
(drive.py), deleted when they are older than the client's "Keep selfies for". Only ever read through this server."""
import logging

from app.db.supabase import get_supabase
from app.staff_attendance import db, drive, location
from app.staff_attendance.clock import ist, long_day, nice, pretty_distance

logger = logging.getLogger(__name__)

BUCKET = "attendance-selfies"


def _store():  # tests replace this
    return get_supabase().storage.from_(BUCKET)


def save(company: dict, staff: dict, kind: str, at: int, photo: bytes) -> str | None:
    """→ its path in the bucket, or None: the attendance itself never waits for a photo that can't be kept."""
    path = f"{company['id']}/{at}-{staff['id']}-{kind}.jpg"
    try:
        _store().upload(path, photo, {"content-type": "image/jpeg", "upsert": "true"})
        return path
    except Exception as e:
        logger.error("attendance: selfie not kept, company %s: %s", company["id"], type(e).__name__)
        return None


def load(company: dict, mark: dict) -> bytes | None:
    if mark["selfie_deleted"]:
        return None
    try:
        if mark["drive_file_id"]:
            return drive.download(company, mark["drive_file_id"])
        return _store().download(mark["selfie_file"]) if mark["selfie_file"] else None
    except Exception as e:
        logger.warning("attendance: selfie of mark %s not read: %s", mark["id"], type(e).__name__)
        return None


# ---------- the minute job ----------

def _about(company: dict, staff: dict, m: dict) -> dict:
    """What the Drive file is called and says. Times are OUR server's (India time), never the phone's.
    Name: "2026-11-23 09-20 AM IN.jpg"
    Text: "Arun · IN · 23 Nov 2026 09:20 AM · Main office · 15 m from office, GPS ±12 m · Status: On time · Flags: none" """
    day, kind, time = ist(m["at"])["day"], m["kind"].upper(), nice(m["at"])
    office = "Field staff" if staff["field_staff"] else (location.office_for(company, staff) or {}).get("name") or "No office saved"
    if m["distance_m"] is not None:
        where = f"{pretty_distance(m['distance_m'])} from office" + (f", GPS ±{m['accuracy_m']} m" if m["accuracy_m"] else "")
    else:
        where = "location saved" if m["lat"] is not None else "no location"
    return {
        "name": f"{day} {time.replace(':', '-')} {kind}{' (refused)' if m['review'] == 'rejected' else ''}.jpg", "month": day[:7],
        "description": " · ".join([staff["name"], kind, f"{long_day(day)} {time}", office, where, f"Status: {m['status']}",
                                   f"Flags: {m['flags'] or 'none'}"])}


def move_to_drive() -> None:
    """A client whose Drive fails (full, access removed) is tried again next minute and never holds up the others."""
    for company in db.companies():
        if company["status"] == "suspended" or not company["drive_refresh_token"]:
            continue
        for m in db.selfies_to_upload(company["id"], 20):
            try:
                staff = db.staff_by_id(company["id"], m["staff_id"])
                file_id = drive.upload(company, staff, _store().download(m["selfie_file"]), **_about(company, staff, m))
                db.update_mark(company["id"], m["id"], {"drive_file_id": file_id, "selfie_file": None})
                _store().remove([m["selfie_file"]])
            except Exception as e:
                logger.error("attendance: selfie not moved to Drive, company %s mark %s: %s", company["id"], m["id"], e)
                break


def delete_old(t: int) -> None:
    """0 = keep them for ever. The attendance records always stay."""
    for company in db.companies():
        if company["status"] == "suspended" or not company["keep_selfie_days"]:
            continue
        for m in db.selfies_to_delete(company["id"], t - company["keep_selfie_days"] * 86400):
            try:
                if m["drive_file_id"] and company["drive_refresh_token"] and not drive.remove(company, m["drive_file_id"]):
                    continue
                if m["selfie_file"]:
                    _store().remove([m["selfie_file"]])
                db.update_mark(company["id"], m["id"], {"selfie_deleted": 1, "selfie_file": None, "drive_file_id": None})
            except Exception as e:
                logger.error("attendance: old selfie not deleted, company %s mark %s: %s", company["id"], m["id"], e)
                break
