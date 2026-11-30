"""Where a lead came from, as the 11 source keys Lead Reply follow-ups pick from, and whether a lead
started from a Meta ad (Settings > Auto-Reply's "Meta Ads" row).

A chat that started from an ad carries leads.ad_campaign_id. The ad's platform is on ad_campaigns:
'google' for a Google ad (a tagged wa.me link, google_ads_attribution.py); anything else is Meta
(click-to-WhatsApp, platform 'whatsapp'). The ad wins over the channel, as it always has.
"""
import logging

logger = logging.getLogger(__name__)

SOURCE_KEYS: tuple[str, ...] = (
    "whatsapp", "meta_ads", "google_ads", "instant_forms", "instagram", "facebook",
    "telegram", "justdial", "indiamart", "website", "upload",
)
SOURCE_LABELS: dict[str, str] = {
    "whatsapp": "WhatsApp", "meta_ads": "Meta Ads", "google_ads": "Google Ads",
    "instant_forms": "Instant forms", "instagram": "Instagram", "facebook": "Facebook",
    "telegram": "Telegram", "justdial": "JustDial", "indiamart": "IndiaMART",
    "website": "Website / API", "upload": "Uploaded list", "other": "Other",
}
# Sources where the lead coming in is itself the enquiry, so a lead who never wrote still counts as
# "their last message" at created_at. An uploaded list is not one: uploading never starts a follow-up.
FORM_SOURCE_KEYS = frozenset({"instant_forms", "justdial", "indiamart", "website"})

_BY_LEAD_SOURCE = {
    "whatsapp": "whatsapp", "meta_form": "instant_forms", "instagram": "instagram",
    "facebook": "facebook", "telegram": "telegram", "justdial": "justdial", "indiamart": "indiamart",
    "website": "website", "api": "website", "store": "website", "upload": "upload",
}

# ad_campaigns.id -> platform. A campaign's platform never changes, so one read per process is enough.
_PLATFORM: dict[str, str] = {}


def ad_platforms(db, campaign_ids) -> dict[str, str]:
    """campaign id -> platform ('' when unreadable), cached for the life of the process."""
    wanted = [str(c) for c in {str(c) for c in campaign_ids if c} if str(c) not in _PLATFORM]
    for i in range(0, len(wanted), 200):
        batch = wanted[i:i + 200]
        try:
            rows = db.table("ad_campaigns").select("id, platform").in_("id", batch).execute().data or []
        except Exception as e:  # noqa: BLE001
            logger.warning("lead_sources: ad platforms not read (%s)", type(e).__name__)
            return {str(c): _PLATFORM.get(str(c), "") for c in campaign_ids if c}
        for r in rows:
            _PLATFORM[str(r["id"])] = (r.get("platform") or "").lower()
        for c in batch:
            _PLATFORM.setdefault(c, "")
    return {str(c): _PLATFORM.get(str(c), "") for c in campaign_ids if c}


def source_key(lead: dict, platforms: dict[str, str] | None = None) -> str:
    """One of SOURCE_KEYS, or 'other' (only "every source" matches it)."""
    campaign = lead.get("ad_campaign_id")
    if campaign:
        platform = (platforms or {}).get(str(campaign), "")
        return "google_ads" if platform == "google" else "meta_ads"
    return _BY_LEAD_SOURCE.get((lead.get("source") or "").lower(), "other")


def is_meta_ad_lead(db, lead: dict | None) -> bool:
    """True when the lead's chat started from a Meta ad. Never raises."""
    campaign = (lead or {}).get("ad_campaign_id")
    if not campaign:
        return False
    return ad_platforms(db, [campaign]).get(str(campaign), "") != "google"
