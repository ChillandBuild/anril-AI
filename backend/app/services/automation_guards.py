"""Gates shared by every automated outbound path, and Settings > Auto-Reply.

Settings > Auto-Reply has two master switches and a per-source table (owner, 2026-11-12):
  - AI Replies (`ai_auto_reply_enabled`): every AI-written message: replies and their
    fallbacks, the fixed file lines (inbound_media), the typing indicator, re-engagement, silence nudges.
  - Instant Templates (`instant_templates_enabled`): the template a connector sends the
    moment a new lead arrives (Instant forms, IndiaMART, JustDial, website/API
    Auto-Messages) and the partner app's sends.
  - `auto_reply_sources`: JSON {source_key: {"ai": bool, "template": bool}}, one row per
    SOURCES entry. A missing key means ON, so a source added later starts on.
A message goes out only when its master switch AND its row are on. For an AI reply both
the chat channel's row and the lead's own source row must be on (an IndiaMART lead
chatting on WhatsApp needs WhatsApp and IndiaMART on). A chat that started from a Meta ad
also needs the "Meta Ads" row (it is matched by the ad, not by leads.source: pass
from_meta_ad, see lead_sources.is_meta_ad_lead).

A NEW connector: add it to SOURCES (it appears on the settings page by itself) and call
instant_template_allowed / ai_replies_allowed before sending.
tests/test_auto_reply_off.py fails for any module that sends without a check.

Deliberately NOT gated: sends a team member triggers by hand (chat, broadcasts, scheduled
templates, Share product, previews, instant-form resend), the STOP confirmation, and
payment messages.

lead_blocks_automated_outbound is deliberately narrow: ONLY the three lead-level checks
that reengagement_service and silence_nudge genuinely share. reengagement does not check
ai_enabled/converted_at/blocked_at, so those are NOT there.
"""
import json
import logging
from dataclasses import dataclass

from app.config_dynamic import get_setting

logger = logging.getLogger(__name__)

AI_MASTER_KEY = "ai_auto_reply_enabled"
TEMPLATE_MASTER_KEY = "instant_templates_enabled"
SOURCES_KEY = "auto_reply_sources"


@dataclass(frozen=True)
class Source:
    key: str
    label: str
    group: str  # "channel" | "lead"
    template: bool  # has an instant template to switch
    ai: bool  # has AI replies to switch
    hint: str = ""
    lead_sources: tuple[str, ...] = ()  # leads.source values that belong to this row


SOURCES: tuple[Source, ...] = (
    Source("whatsapp", "WhatsApp", "channel", template=False, ai=True),
    Source("instagram", "Instagram", "channel", template=False, ai=True),
    Source("facebook", "Facebook", "channel", template=False, ai=True),
    Source("telegram", "Telegram", "channel", template=False, ai=True),
    # Matched by the lead's ad (leads.ad_campaign_id, a non-Google platform), not by leads.source.
    Source("meta_ads", "Meta Ads", "lead", template=False, ai=True,
           hint="WhatsApp chats that started from a Meta ad"),
    Source("instant_forms", "Instant forms", "lead", template=True, ai=True,
           hint="Facebook & Instagram lead ads", lead_sources=("meta_form",)),
    Source("indiamart", "IndiaMART", "lead", template=True, ai=True, lead_sources=("indiamart",)),
    Source("justdial", "JustDial", "lead", template=True, ai=True, lead_sources=("justdial",)),
    Source("website", "Website form", "lead", template=True, ai=True,
           hint="Auto-Messages", lead_sources=("website", "api", "store")),
    Source("partner", "Your other app", "lead", template=True, ai=False,
           hint="Templates and texts your partner app asks us to send"),
)
_BY_KEY = {s.key: s for s in SOURCES}
_ROW_FOR_LEAD_SOURCE = {ls: s.key for s in SOURCES for ls in s.lead_sources}
META_ADS_ROW = "meta_ads"

# Is each Settings > Auto-Reply row connected? Shown on the page only: an unconnected row's
# switches read OFF and can't be turned on until it is connected. The reply guards below do NOT
# check this: a message can only arrive on a channel that works, and a lead can only come from a
# source that is connected, so blocking there could only silence real chats (a WhatsApp line
# shared by several businesses, a WhatsApp ad chat with no Meta Ads account linked).
# Rows not listed (meta_ads, website, partner) have nothing to connect and always count.
CONNECTION_KEYS: dict[str, tuple[str, ...]] = {
    "whatsapp": ("meta_phone_number_id", "meta_access_token"),
    "instagram": ("instagram_page_id", "instagram_access_token"),
    "facebook": ("facebook_page_id", "facebook_access_token"),
    "telegram": ("telegram_bot_token",),
    "indiamart": ("indiamart_ingest_token",),
    "justdial": ("justdial_ingest_token",),
    "instant_forms": ("facebook_page_id", "facebook_access_token"),
}


def _filled_setting_keys(tenant_id: str) -> set[str]:
    """Which connection settings this tenant has set: one query for all of them."""
    from app.db.supabase import get_supabase
    wanted = sorted({k for keys in CONNECTION_KEYS.values() for k in keys})
    rows = (get_supabase().table("app_settings").select("key,value")
            .eq("tenant_id", tenant_id).in_("key", wanted).execute()).data or []
    return {r["key"] for r in rows if r.get("value")}


def _has_whatsapp_number(tenant_id: str) -> bool:
    """A WhatsApp number on the Numbers page also connects WhatsApp (businesses sharing one line)."""
    from app.db.supabase import get_supabase
    rows = (get_supabase().table("phone_numbers").select("id").eq("tenant_id", tenant_id)
            .not_.is_("meta_phone_number_id", "null").limit(1).execute()).data or []
    return bool(rows)


def channel_connections(tenant_id: str) -> dict[str, bool]:
    """{row key: is it connected} for every SOURCES row. A failed read counts everything as
    connected: a database blip must not lock the owner's switches."""
    try:
        have = _filled_setting_keys(tenant_id)
        result = {s.key: all(k in have for k in CONNECTION_KEYS.get(s.key, ())) for s in SOURCES}
        if not result["whatsapp"]:
            result["whatsapp"] = _has_whatsapp_number(tenant_id)
        return result
    except Exception as e:
        logger.warning(f"channel_connections read failed for {tenant_id}: {e}")
        return {s.key: True for s in SOURCES}


def parse_source_flags(raw: str | None) -> dict[str, dict[str, bool]]:
    """Stored JSON -> {key: {"ai": bool, "template": bool}}. Junk reads as 'all on'."""
    try:
        data = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        logger.warning("auto_reply_sources is not valid JSON; treating every source as on")
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: {f: v[f] for f in ("ai", "template") if isinstance(v.get(f), bool)}
            for k, v in data.items() if isinstance(v, dict)}


def validate_source_flags(raw: str) -> str:
    """For the settings save: only known sources and switches, booleans only. Returns
    the normalised JSON; raises ValueError with a plain message."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        raise ValueError("Auto-reply sources must be JSON")
    if not isinstance(data, dict):
        raise ValueError("Auto-reply sources must be an object")
    clean: dict[str, dict[str, bool]] = {}
    for key, flags in data.items():
        source = _BY_KEY.get(key)
        if not source or not isinstance(flags, dict):
            raise ValueError(f"Unknown auto-reply source: {key}")
        for field, value in flags.items():
            if field not in ("ai", "template") or not getattr(source, field) or not isinstance(value, bool):
                raise ValueError(f"{source.label} has no '{field}' switch")
        clean[key] = dict(flags)
    return json.dumps(clean, sort_keys=True)


def normalize_auto_reply_updates(updates: dict) -> None:
    """Validate and normalise the Auto-Reply keys of a settings save, in place. Used by
    Settings (tenant) and the operator console. Masters: true/false (bool or string).
    Raises ValueError with a plain message."""
    for key in (AI_MASTER_KEY, TEMPLATE_MASTER_KEY):
        if key not in updates:
            continue
        value = updates[key]
        if isinstance(value, bool):
            updates[key] = "true" if value else "false"
        elif value not in ("true", "false"):
            raise ValueError(f"{key} must be true or false")
    if SOURCES_KEY in updates:
        updates[SOURCES_KEY] = validate_source_flags(updates[SOURCES_KEY])


def source_rows(tenant_id: str) -> list[dict]:
    """Every SOURCES row with its current on/off state (None = the row has no such switch)."""
    flags = _flags(tenant_id)
    return [
        {"key": s.key, "label": s.label, "group": s.group, "hint": s.hint,
         "ai": _row_on(flags, s.key, "ai") if s.ai else None,
         "template": _row_on(flags, s.key, "template") if s.template else None}
        for s in SOURCES
    ]


def ai_reply_block_reason(tenant_id: str, channel: str | None, lead_source: str | None,
                          from_meta_ad: bool = False) -> str | None:
    """Why Settings > Auto-Reply stops an AI reply to this lead, in plain words, or None."""
    if not master_switch_on(tenant_id):
        return "AI Replies is switched off for the whole business"
    flags = _flags(tenant_id)
    if channel in _BY_KEY and not _row_on(flags, channel, "ai"):
        return f"AI replies are switched off for {_BY_KEY[channel].label}"
    row = _ROW_FOR_LEAD_SOURCE.get(lead_source or "")
    if row and not _row_on(flags, row, "ai"):
        return f"AI replies are switched off for {_BY_KEY[row].label} leads"
    if from_meta_ad and not _row_on(flags, META_ADS_ROW, "ai"):
        return "AI replies are switched off for Meta Ads leads"
    return None


def _flags(tenant_id: str) -> dict[str, dict[str, bool]]:
    return parse_source_flags(get_setting(SOURCES_KEY, tenant_id=tenant_id))


def _row_on(flags: dict, key: str | None, field: str) -> bool:
    return not key or flags.get(key, {}).get(field, True)


def master_switch_on(tenant_id: str) -> bool:
    """The AI Replies master switch. Callers decide whether an off switch consumes their
    job or leaves it queued."""
    return get_setting(AI_MASTER_KEY, fallback="true", tenant_id=tenant_id) != "false"


def template_master_on(tenant_id: str) -> bool:
    return get_setting(TEMPLATE_MASTER_KEY, fallback="true", tenant_id=tenant_id) != "false"


def ai_replies_allowed(tenant_id: str, channel: str | None, lead_source: str | None = None,
                       from_meta_ad: bool = False) -> bool:
    """AI master on, the chat channel's row on, the lead's source row on, and for a chat that
    started from a Meta ad the Meta Ads row on."""
    if not master_switch_on(tenant_id):
        return False
    flags = _flags(tenant_id)
    channel_row = channel if channel in _BY_KEY else None
    return (_row_on(flags, channel_row, "ai")
            and _row_on(flags, _ROW_FOR_LEAD_SOURCE.get(lead_source or ""), "ai")
            and (not from_meta_ad or _row_on(flags, META_ADS_ROW, "ai")))


def ai_replies_allowed_for_lead(db, tenant_id: str, channel: str, lead_id: str) -> bool:
    """Same, reading the lead's source. A failed read falls back to the channel check.
    A blocked lead never gets an automatic reply (full block, services/blocked_guard.py)."""
    from app.services.lead_sources import is_meta_ad_lead

    lead_source = None
    from_meta_ad = False
    try:
        rows = (db.table("leads").select("source,blocked_at,ad_campaign_id").eq("id", lead_id).eq("tenant_id", tenant_id)
                .limit(1).execute()).data or []
        lead_source = rows[0].get("source") if rows else None
        if rows and rows[0].get("blocked_at"):
            return False
        from_meta_ad = bool(rows) and is_meta_ad_lead(db, rows[0])
    except Exception as e:
        logger.warning(f"Lead source read failed for {lead_id}: {e}")
    return ai_replies_allowed(tenant_id, channel, lead_source, from_meta_ad)


def instant_template_allowed(tenant_id: str, source_key: str) -> bool:
    """Instant Templates master on and this source's template row on."""
    return template_master_on(tenant_id) and _row_on(_flags(tenant_id), source_key, "template")


def lead_blocks_automated_outbound(lead: dict) -> str | None:
    """Return a human-readable skip reason, or None if sending is allowed."""
    from app.services.wa_identity import address
    if not address(lead):
        return "no phone"  # neither a phone nor a WhatsApp ID
    if lead.get("whatsapp_undeliverable"):
        return "whatsapp undeliverable"
    if lead.get("opted_out"):
        return "opted out"
    if lead.get("blocked_at"):
        return "blocked"  # full block: staff blocked this person, nothing automated goes out
    return None
