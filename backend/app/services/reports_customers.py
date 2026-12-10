"""Reports > Customers: first chat -> hot -> paid, new vs repeat buyers, where people came from.

New chats = people who came in through a chat channel (WhatsApp, Instagram, QR, Instant form...) and whose
record was created in the days. Hot = segment A. Paid (buyers) = people with a paid order in the days;
repeat = they had a paid order before the days. The funnel follows the new chats of the days: how many
turned hot, how many have paid since.
"""
from datetime import datetime, timezone

from app.services.reports_common import Flags, Period, chunks, count_phrase, paged, plural, safe, sentence
from app.services.reports_data import buyers_split, is_hot, new_chats, new_leads, won_deals

CAME_FROM_LABELS = {
    "qr": "QR code", "instant_form": "Instant form", "google_ads": "Google Ads", "meta_ad": "Meta ad",
    "organic": "Chatted with you directly", "upload": "Uploaded list", "manual": "Added by hand",
    "indiamart": "IndiaMART", "justdial": "JustDial", "website": "Website", "api": "Website form", "store": "Store",
}


def came_from_key(lead: dict, platforms: dict[str, str]) -> str:
    """Where one person came from, first touch first: QR, Instant form, an ad, a direct chat, a list."""
    if lead.get("qr_link_id") or lead.get("source") == "qr":
        return "qr"
    source = lead.get("source") or ""
    if source == "meta_form":
        return "instant_form"
    if lead.get("ad_campaign_id"):
        return "google_ads" if platforms.get(str(lead["ad_campaign_id"])) == "google" else "meta_ad"
    if source in ("whatsapp", "instagram", "facebook", "telegram"):
        return "organic"
    return source or "organic"


def campaign_platforms(db, tenant_id: str) -> dict[str, str]:
    rows = paged(lambda: db.table("ad_campaigns").select("id,platform").eq("tenant_id", tenant_id))
    return {str(r["id"]): r.get("platform") or "" for r in rows}


def cohort_buyer_ids(db, tenant_id: str, lead_ids: list[str]) -> set[str]:
    """Which of these people have a paid order (any time)."""
    out: set[str] = set()
    for part in chunks(lead_ids):
        rows = paged(lambda part=part: db.table("deals").select("id,lead_id").eq("tenant_id", tenant_id)
                     .eq("stage", "won").in_("lead_id", part))
        out |= {r["lead_id"] for r in rows if r.get("lead_id")}
    return out


def _now() -> datetime:
    return datetime.now(timezone.utc)


def reason_group(text: str | None, chips: list[str]) -> str:
    """The part before " · " matched (any capitals) to this business's reason chips, else "Other"."""
    head = " ".join((text or "").split(" · ")[0].split()).lower()
    for chip in chips:
        if chip.lower() == head:
            return chip
    return "Other"


def _lost_leads(db, tenant_id: str, period: Period) -> list[dict]:
    return paged(lambda: db.table("leads").select("id,name,phone,lost_reason").eq("tenant_id", tenant_id)
                 .is_("deleted_at", "null").gte("lost_at", period.start_iso).lt("lost_at", period.end_iso))


def lost_reasons(db, tenant_id: str, period: Period) -> list[dict]:
    """Why people did not buy, in the days: top 5 reasons, the rest under "Other"."""
    from app.services import lost_reasons as chips_mod
    chips = chips_mod.choices(db, tenant_id)
    counts: dict[str, int] = {}
    for lead in _lost_leads(db, tenant_id, period):
        g = reason_group(lead.get("lost_reason"), chips)
        counts[g] = counts.get(g, 0) + 1
    named = sorted(((k, n) for k, n in counts.items() if k != "Other"), key=lambda kv: (-kv[1], kv[0]))
    other = counts.get("Other", 0) + sum(n for _, n in named[5:])
    rows = [{"reason": k, "count": n} for k, n in named[:5]]
    if other:
        rows.append({"reason": "Other", "count": other})
    return rows


def lost_reason_leads(db, tenant_id: str, period: Period, reason: str) -> list[dict]:
    from app.services import lost_reasons as chips_mod
    chips = chips_mod.choices(db, tenant_id)
    named = {}
    for lead in _lost_leads(db, tenant_id, period):
        named.setdefault(reason_group(lead.get("lost_reason"), chips), []).append(lead)
    ranked = sorted(((k, v) for k, v in named.items() if k != "Other"), key=lambda kv: (-len(kv[1]), kv[0]))
    if reason == "Other":
        return named.get("Other", []) + [lead for _, v in ranked[5:] for lead in v]
    return named.get(reason, []) if reason in [k for k, _ in ranked[:5]] else []


def quiet_with_dates(db, tenant_id: str, now: datetime) -> dict[str, datetime]:
    """Past buyers whose latest paid order is 60+ days old, oldest first: {lead_id: last bought}."""
    from app.services.automation_guards import lead_blocks_automated_outbound
    from app.services.comeback_offer import QUIET_AFTER_PURCHASE, UNHAPPY_MAX_STARS, _parse
    last: dict[str, datetime] = {}
    for d in paged(lambda: db.table("deals").select("id,lead_id,won_at").eq("tenant_id", tenant_id).eq("stage", "won")):
        at = _parse(d.get("won_at"))
        if d.get("lead_id") and at and (d["lead_id"] not in last or at > last[d["lead_id"]]):
            last[d["lead_id"]] = at
    ids = [i for i, at in last.items() if at <= now - QUIET_AFTER_PURCHASE]
    if not ids:
        return {}
    unhappy = {r["lead_id"] for r in safe(lambda: paged(lambda: db.table("customer_feedback").select("id,lead_id")
                                                        .eq("tenant_id", tenant_id).lte("stars", UNHAPPY_MAX_STARS)), [], "feedback")
               if r.get("lead_id")}
    keep: list[str] = []
    for part in chunks([i for i in ids if i not in unhappy]):
        rows = paged(lambda part=part: db.table("leads").select(
            "id,phone,wa_user_id,opted_out,blocked_at,whatsapp_undeliverable,archived_at,deleted_at")
            .eq("tenant_id", tenant_id).in_("id", part))
        keep += [r["id"] for r in rows if not lead_blocks_automated_outbound(r) and not r.get("archived_at") and not r.get("deleted_at")]
    return {i: last[i] for i in sorted(keep, key=lambda i: last[i])}


def quiet_buyers(db, tenant_id: str, now: datetime) -> list[str]:
    return list(quiet_with_dates(db, tenant_id, now))


def compute(db, tenant_id: str, period: Period, flags: Flags) -> tuple[dict, dict]:
    chats = new_chats(db, tenant_id, period)
    hot = [lead for lead in chats if is_hot(lead)]
    split = buyers_split(db, tenant_id, period, won_deals(db, tenant_id, period))
    bought = cohort_buyer_ids(db, tenant_id, [lead["id"] for lead in chats])
    platforms = campaign_platforms(db, tenant_id)

    counts: dict[str, int] = {}
    for lead in new_leads(db, tenant_id, period):
        key = came_from_key(lead, platforms)
        counts[key] = counts.get(key, 0) + 1
    came_from = [{"key": k, "label": CAME_FROM_LABELS.get(k, k.replace("_", " ").capitalize()), "count": n,
                  "people": {"metric": "came_from", "id": k}}
                 for k, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]

    numbers = {"first_chats": len(chats), "hot": len(hot), "paid": len(split["buyer_ids"]),
               "new_buyers": len(split["new_ids"]), "repeat_buyers": len(split["repeat_ids"]),
               "warm": sum(1 for c in chats if (c.get("segment") or "").upper() == "B"),
               "cold": sum(1 for c in chats if (c.get("segment") or "").upper() == "C")}
    funnel = [
        {"key": "first_chats", "label": "First chat", "count": len(chats), "people": {"metric": "new_chats"}},
        {"key": "hot", "label": "Turned hot", "count": len(hot), "people": {"metric": "hot"}},
        {"key": "paid", "label": "Paid", "count": len(bought), "people": {"metric": "funnel_paid"}},
    ]
    why = safe(lambda: lost_reasons(db, tenant_id, period), [], "lost reasons")
    why = [{"key": r["reason"], "label": r["reason"], "count": r["count"], "people": {"metric": "lost_reason", "id": r["reason"]}} for r in why]
    quiet = safe(lambda: quiet_buyers(db, tenant_id, _now()), [], "gone quiet")
    return numbers, {"funnel": funnel, "came_from": came_from, "lost_reasons": why,
                     "gone_quiet": {"count": len(quiet), "people": {"metric": "gone_quiet"}}}


def in_short(numbers: dict, before: dict | None) -> str:
    b = before or {}
    parts = [count_phrase(numbers.get("first_chats"), b.get("first_chats"), "new chat")]
    if numbers.get("hot"):
        parts.append(f"{numbers['hot']} hot")
    if numbers.get("paid"):
        mix = ""
        if numbers.get("repeat_buyers"):
            mix = f" ({numbers['repeat_buyers']} came back)"
        parts.append(f"{plural(numbers['paid'], 'person')} paid{mix}")
    return sentence(parts, "No new chats in these days.")
