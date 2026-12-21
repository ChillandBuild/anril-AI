"""WhatsApp messages of the attendance number: the shapes this feature needs, and sending them.

The number is the client's own spare number, connected in Anril; its token is the client's WhatsApp token in Anril's
settings (nothing is stored twice). Blocking calls, like the rest of this package."""
import logging
import re
import unicodedata

import httpx

from app.config_dynamic import get_setting
from app.services.meta_graph import GRAPH_BASE as GRAPH

logger = logging.getLogger(__name__)

SECONDS, FILE_SECONDS = 15, 60  # one stalled call must not hold a webhook or the minute job
BODY = 1024                     # interactive message body limit


def cut(value, n: int) -> str:
    """At most n characters, never splitting one: an emoji with a skin tone or a Tamil letter with its vowel sign stays whole."""
    s = "" if value is None else str(value)
    if len(s) <= n:
        return s
    clusters: list[str] = []
    for ch in s:
        joins = clusters and (unicodedata.category(ch)[0] == "M" or ch == "\u200d" or "\U0001f3fb" <= ch <= "\U0001f3ff"
                              or clusters[-1].endswith("\u200d"))
        if joins:
            clusters[-1] += ch
        else:
            clusters.append(ch)
    out = ""
    for c in clusters:
        if len(out) + len(c) > n:
            break
        out += c
    return out


def show_phone(phone: str | None) -> str:
    """ "919876543210" → "91 98765 43210" """
    p = phone or ""
    return f"{p[:-10]} {p[-10:-5]} {p[-5:]}" if len(p) > 10 else p


# ---------- sending ----------

def _token(company: dict) -> str:
    return get_setting("meta_access_token", tenant_id=company["tenant_id"]) or ""


def headers(company: dict) -> dict:
    return {"Authorization": f"Bearer {_token(company)}"}


def _deliver(company: dict, payload: dict) -> bool:
    """One message to Meta (tests replace this)."""
    try:
        res = httpx.post(f"{GRAPH}/{company['phone_number_id']}/messages", json=payload, headers=headers(company), timeout=SECONDS)
    except httpx.HTTPError as e:
        logger.error("attendance: WhatsApp send failed for company %s: %s", company["id"], type(e).__name__)
        return False
    if res.is_success:
        return True
    logger.error("attendance: WhatsApp refused a message of company %s: HTTP %s %s", company["id"], res.status_code, res.text[:500])
    return False


def send(company: dict, to: str, message: dict, even_if_paused: bool = False) -> bool:
    """A paused company sends nothing, from any job or page. even_if_paused: only the bot's one-line "paused" answer."""
    if company.get("status") == "suspended" and not even_if_paused:
        return False
    return _deliver(company, {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, **message})


def text(body: str) -> dict:
    return {"type": "text", "text": {"body": body}}


def buttons(body: str, btns: list[dict]) -> dict:
    """Up to 3 tap buttons [{"id", "title"}] (titles max 20 characters)."""
    return {"type": "interactive", "interactive": {
        "type": "button", "body": {"text": cut(body, BODY)},
        "action": {"buttons": [{"type": "reply", "reply": {"id": b["id"], "title": cut(b["title"], 20)}} for b in btns]},
    }}


def menu(body: str, button: str, rows: list[dict], section_title: str = "Menu") -> dict:
    """A list: one button that opens up to 10 rows {"id", "title", "description"?}."""
    shown = [{"id": r["id"], "title": cut(r["title"], 24),
              **({"description": cut(r["description"], 72)} if r.get("description") else {})} for r in rows[:10]]
    return {"type": "interactive", "interactive": {
        "type": "list", "body": {"text": cut(body, BODY)},
        "action": {"button": cut(button, 20), "sections": [{"title": cut(section_title, 24), "rows": shown}]},
    }}


def link_button(body: str, title: str, url: str) -> dict:
    return {"type": "interactive", "interactive": {
        "type": "cta_url", "body": {"text": cut(body, BODY)},
        "action": {"name": "cta_url", "parameters": {"display_text": cut(title, 20), "url": url}},
    }}


def template(name: str, params: list, lang: str = "en", quick_replies: list[str] = ()) -> dict:
    """An approved template. A parameter can't hold a new line. quick_replies: the payloads of its buttons, in order."""
    def one_line(p) -> str:
        return cut(re.sub(r"\s*\n\s*", " · ", str(p)), 1000)

    return {"type": "template", "template": {
        "name": name, "language": {"code": lang},
        "components": [
            {"type": "body", "parameters": [{"type": "text", "text": one_line(p)} for p in params]},
            *({"type": "button", "sub_type": "quick_reply", "index": str(i), "parameters": [{"type": "payload", "payload": q}]}
              for i, q in enumerate(quick_replies)),
        ],
    }}


# ---------- files ----------

def media(company: dict, media_id: str, max_bytes: int = 5_000_000) -> bytes:
    """A file someone sent (the employer's staff Excel). Raises when it can't be fetched or is too big."""
    with httpx.Client(headers=headers(company)) as client:
        found = client.get(f"{GRAPH}/{media_id}", params={"phone_number_id": company["phone_number_id"]}, timeout=SECONDS)
        found.raise_for_status()
        info = found.json()
        if int(info.get("file_size") or 0) > max_bytes:
            raise ValueError("file too big")
        with client.stream("GET", info["url"], timeout=FILE_SECONDS) as res:
            res.raise_for_status()
            out = b""
            for part in res.iter_bytes():
                out += part
                if len(out) > max_bytes:
                    raise ValueError("file too big")
    return out


def upload(company: dict, data: bytes, mime: str, filename: str) -> str | None:
    """→ the media id for doc(), or None when Meta did not take it."""
    if company.get("status") == "suspended":
        return None
    try:
        res = httpx.post(f"{GRAPH}/{company['phone_number_id']}/media", headers=headers(company), timeout=FILE_SECONDS,
                         data={"messaging_product": "whatsapp", "type": mime}, files={"file": (filename, data, mime)})
        if res.is_success:
            return res.json().get("id")
        logger.error("attendance: WhatsApp upload refused: HTTP %s %s", res.status_code, res.text[:300])
    except httpx.HTTPError as e:
        logger.error("attendance: WhatsApp upload failed: %s", type(e).__name__)
    return None


def doc(media_id: str, filename: str, caption: str = "") -> dict:
    return {"type": "document", "document": {"id": media_id, "filename": filename, **({"caption": caption} if caption else {})}}
