"""The header part of a template send, built in one place (Set up templates, phase 4).

A template approved with a header must carry one on every send, or Meta refuses it (#132012). What goes in it
depends on the template's header_source (migration 407):
  fixed  -> the one stored file (header_media_url), the same for everyone
  record -> this customer's own file (record_files.pick), uploaded under the number that sends
  anril  -> a file Anril makes per send; only the bill sender builds that, so asking here is a bug
A text header with {{1}} gets the customer's name.

The rule that matters most: a "record" template NEVER falls back to header_media_url. That column holds the sample
WhatsApp reviewed (say, Priya's sample invoice); sending it would hand one customer's file to another. No file for
this customer -> record_files.NoFile, and the caller lists the message under Couldn't send."""
from __future__ import annotations

import re

from app.services.record_files import NoFile

_VAR = re.compile(r"\{\{\d+\}\}")
MEDIA = ("IMAGE", "VIDEO", "DOCUMENT")
# message_templates columns this module reads; add them to any select that feeds it.
COLS = "header_media_type,header_media_url,header_text,header_source"


def source(template: dict | None) -> str:
    t = template or {}
    if (t.get("header_media_type") or "").upper() not in MEDIA:
        return "none"
    return t.get("header_source") or "fixed"


def sending_number(tenant_id: str, phone_number_id: str | None) -> str | None:
    """The number send_template_message will use when the caller names none (meta_cloud._creds)."""
    if phone_number_id:
        return phone_number_id
    from app.config_dynamic import get_setting
    return get_setting("meta_phone_number_id", tenant_id=tenant_id)


def fixed_components(template: dict | None, lead_name: str | None) -> list[dict]:
    """The header when no customer's file is involved: the stored file, or the text header."""
    t = template or {}
    media = (t.get("header_media_type") or "").upper()
    if media in MEDIA:
        link = t.get("header_media_url")
        if not link:
            raise NoFile("This message has no file on top yet. Add one on the Templates page.")
        kind = media.lower()
        return [{"type": "header", "parameters": [{"type": kind, kind: {"link": link}}]}]
    if _VAR.search(t.get("header_text") or ""):
        return [{"type": "header", "parameters": [{"type": "text", "text": lead_name or "Customer"}]}]
    return []


async def components(db, tenant_id: str, template: dict | None, *, lead_id: str | None = None,
                     lead_name: str | None = None, deal_id: str | None = None, booking_id: str | None = None,
                     phone_number_id: str | None = None, test: bool = False) -> list[dict]:
    """The header component list for one send. test=True (a test send to the owner) uses the stored sample.
    Pass the same phone_number_id to send_template_message, or None to both."""
    src = source(template)
    if src == "anril":
        raise ValueError(f"{template.get('name')}: a file Anril makes is built by its own sender")
    if src != "record" or test:
        return fixed_components(template, lead_name)
    from app.services import record_files
    row = record_files.pick(db, tenant_id, lead_id=lead_id, template_name=template["name"], deal_id=deal_id,
                            booking_id=booking_id)
    if not row:
        raise NoFile()
    number = sending_number(tenant_id, phone_number_id)
    if not number:
        raise NoFile("WhatsApp isn't connected, so the file can't go.")
    media_id = await record_files.media_id_for(db, tenant_id, row, number)
    kind = template["header_media_type"].lower()
    media = {"id": media_id, **({"filename": row["filename"]} if kind == "document" else {})}
    return [{"type": "header", "parameters": [{"type": kind, kind: media}]}]
