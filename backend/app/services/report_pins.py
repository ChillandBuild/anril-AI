"""Pinned Ask questions: the question text only, per business, in app_settings (key report_pins)."""
import json

MAX_PINS = 5
PINS_KEY = "report_pins"


def read_pins(db, tenant_id: str) -> list[str]:
    rows = db.table("app_settings").select("value").eq("tenant_id", tenant_id).eq("key", PINS_KEY).limit(1).execute().data or []
    try:
        pins = json.loads(rows[0]["value"]) if rows else []
    except (ValueError, KeyError, TypeError):
        return []
    return [p for p in pins if isinstance(p, str)][:MAX_PINS]


def save_pins(db, tenant_id: str, pins: list[str]) -> None:
    db.table("app_settings").upsert(
        {"key": PINS_KEY, "value": json.dumps(pins), "tenant_id": tenant_id, "is_secret": False},
        on_conflict="tenant_id,key",
    ).execute()
