"""Customers > Groups that fill themselves (customer_groups.kind = 'rule').

A rule is a saved set of the All people filters (routes/leads.py LeadFilters), so a
rule group always holds exactly the people that filtering All people by hand would show.
Nothing is copied: members are worked out from the rule every time the group is read or
used, so people join and leave by themselves. Dates are rolling ("added in the last 60
days"), never fixed, or the group would stop updating.

Stored shape (customer_groups.rule jsonb), every key optional but at least one set:
  segment        "A" | "B" | "C" | "D"           Status Hot / Warm / Cold / Not interested
  buyer          true                            Status Buyers
  came_from      a "Came from" choice of the All people list (qr, google_ads, meta_ad, instant_form,
                 inbound, organic, broadcast, or a plain source): applied by the same code as the list
  source_filter  "inbound" | "organic" | "meta_ads" | "broadcast"   (older groups; kept working)
  broadcast_id   uuid  (only with came_from / source_filter "broadcast")
  ad_campaign_id uuid  (only with came_from "meta_ad" / source_filter "meta_ads")
  added_days     1..365                          Added in the last N days
  assigned_to    caller id | "unassigned" | "ai_agent"
  reply_window   "open" | "closed"
  bought         "repeat" | "quiet"
  tag            a Customers tag (matched ignoring case)
  bought_item_ids    up to 50 catalogue item ids: a won order with any of them (Offers: past buyers)
  bought_within_days 1..730: a won order in the last N days
  spend_min_paise / spend_max_paise
                 total paid (net of refunds, across all deals) at least / at most this many paise.
                 Rupee figures: saved and shown only to people with deals.view.
"""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

IST = timezone(timedelta(hours=5, minutes=30))

# Keys copied straight onto LeadFilters. added_days is turned into date_from.
_FILTER_KEYS = ("segment", "buyer", "came_from", "source_filter", "broadcast_id", "ad_campaign_id",
                "assigned_to", "reply_window", "bought", "tag", "spend_min_paise", "spend_max_paise",
                "bought_item_ids", "bought_within_days")
CAME_FROM_CHOICES = ("qr", "google_ads", "meta_ad", "instant_form", "inbound", "organic", "broadcast",
                     "whatsapp", "instagram", "facebook", "telegram", "indiamart", "justdial", "upload", "csv",
                     "manual", "website", "api", "store")  # keep in step with routes/leads.py
SPEND_KEYS = ("spend_min_paise", "spend_max_paise")
MAX_SPEND_PAISE = 10**11  # 100 crore rupees: a typo guard, not a business limit


class GroupRule(BaseModel):
    segment: str | None = Field(None, pattern="^[ABCD]$")
    buyer: bool | None = None
    source_filter: str | None = Field(None, pattern="^(inbound|organic|meta_ads|broadcast)$")
    came_from: str | None = None
    broadcast_id: str | None = None
    ad_campaign_id: str | None = None
    added_days: int | None = Field(None, ge=1, le=365)
    assigned_to: str | None = Field(None, max_length=64)
    reply_window: str | None = Field(None, pattern="^(open|closed)$")
    bought: str | None = Field(None, pattern="^(repeat|quiet)$")
    tag: str | None = Field(None, max_length=30)
    spend_min_paise: int | None = Field(None, ge=0, le=MAX_SPEND_PAISE)
    spend_max_paise: int | None = Field(None, ge=0, le=MAX_SPEND_PAISE)
    bought_item_ids: list[str] | None = Field(None, max_length=50)
    bought_within_days: int | None = Field(None, ge=1, le=730)

    @field_validator("bought_item_ids")
    @classmethod
    def _item_ids(cls, v):
        ids = list(dict.fromkeys(str(UUID(str(i))) for i in v or []))
        return ids or None

    @field_validator("came_from")
    @classmethod
    def _came_from_known(cls, v):
        if v in (None, "", "all"):
            return None
        if v not in CAME_FROM_CHOICES:
            raise ValueError("Pick one of the 'came from' choices on the list")
        return v

    @field_validator("tag")
    @classmethod
    def _tag_trim(cls, v):
        v = (v or "").strip()
        return v or None

    @field_validator("broadcast_id", "ad_campaign_id")
    @classmethod
    def _uuid(cls, v):
        if v in (None, ""):
            return None
        return str(UUID(str(v)))

    @field_validator("buyer")
    @classmethod
    def _buyer_true_only(cls, v):
        # "Not a buyer" is not a Status choice on All people; keep the rule to what the screen offers.
        return True if v else None

    @model_validator(mode="after")
    def _consistent(self):
        if self.came_from and self.source_filter:
            raise ValueError("Pick one Came from")
        if self.broadcast_id and "broadcast" not in (self.source_filter, self.came_from):
            raise ValueError("A broadcast can only be picked with Came from: Broadcast")
        if self.ad_campaign_id and not (self.source_filter == "meta_ads" or self.came_from == "meta_ad"):
            raise ValueError("A campaign can only be picked with Came from: Meta Ads")
        if self.segment and self.buyer:
            raise ValueError("Pick one Status")
        if (self.spend_min_paise is not None and self.spend_max_paise is not None
                and self.spend_min_paise > self.spend_max_paise):
            raise ValueError("Spend: the least can't be more than the most")
        if not self.as_dict():
            raise ValueError("Add at least one rule")
        return self

    def as_dict(self) -> dict:
        return {k: v for k, v in self.model_dump().items() if v not in (None, "")}


def without_money(rule: dict | None) -> dict | None:
    """The rule minus its rupee figures, for people who cannot see them (no deals.view)."""
    if not rule:
        return rule
    return {k: v for k, v in rule.items() if k not in SPEND_KEYS}


def has_spend(rule: dict | None) -> bool:
    return bool(rule) and any(rule.get(k) is not None for k in SPEND_KEYS)


def parse_rule(raw) -> dict | None:
    """A stored rule as a clean dict, or None when it is missing or no longer valid."""
    if not isinstance(raw, dict):
        return None
    try:
        return GroupRule(**raw).as_dict()
    except Exception:
        return None


def apply_rule(filters, rule: dict):
    """The page's filters narrowed by a group's rule (both must hold), or None when they
    contradict each other (e.g. the page says Warm and the group is Hot people), which
    means nobody matches. `filters` is a LeadFilters; a copy is returned."""
    updates: dict = {"group_id": None}
    for key in _FILTER_KEYS:
        wanted = rule.get(key)
        if wanted in (None, ""):
            continue
        current = getattr(filters, key)
        if key == "bought_item_ids" and current:     # UUIDs on the page, strings in the rule
            current = sorted(str(i) for i in current)
            wanted = sorted(wanted)
        if current not in (None, "") and current != wanted:
            return None
        updates[key] = wanted
    days = rule.get("added_days")
    if days:
        since = (datetime.now(IST).date() - timedelta(days=int(days) - 1)).isoformat()
        current_from = filters.date_from
        updates["date_from"] = max(current_from, since) if current_from else since
    return filters.model_copy(update=updates)


def _rupees(paise: int) -> str:
    rupees = int(paise) // 100
    return f"₹{rupees:,}"


def describe(rule: dict, names: dict | None = None, show_money: bool = True) -> str:
    """One short line for the Groups table, e.g. "Hot · came from broadcast diwali_offer ·
    added in the last 60 days". `names` may hold the broadcast, campaign and caller names."""
    names = names or {}
    parts: list[str] = []
    seg = {"A": "Hot", "B": "Warm", "C": "Cold", "D": "Not interested"}.get(rule.get("segment") or "")
    if seg:
        parts.append(seg)
    if rule.get("buyer"):
        parts.append("Buyers")
    src = {"inbound": "came in by themselves", "organic": "came without an ad",
           "meta_ads": "came from Meta ads", "broadcast": "came from a broadcast"}.get(rule.get("source_filter") or "")
    if rule.get("came_from"):
        src = {"qr": "came from a QR code", "google_ads": "came from Google Ads", "meta_ad": "came from Meta ads",
               "instant_form": "filled an instant form", "inbound": "came in by themselves",
               "organic": "came without an ad", "broadcast": "came from a broadcast"}.get(
            rule["came_from"], f"came from {rule['came_from']}")
    if rule.get("broadcast_id") and names.get("broadcast"):
        src = f"came from broadcast {names['broadcast']}"
    elif rule.get("ad_campaign_id") and names.get("campaign"):
        src = f"came from ad campaign {names['campaign']}"
    if src:
        parts.append(src)
    if rule.get("bought") == "repeat":
        parts.append("bought 2+ times")
    elif rule.get("bought") == "quiet":
        parts.append("not back in 90 days")
    if rule.get("reply_window"):
        parts.append(f"reply window {rule['reply_window']}")
    if rule.get("assigned_to"):
        parts.append({"unassigned": "nobody handling", "ai_agent": "Anril AI handling"}.get(
            rule["assigned_to"], f"handled by {names['caller']}" if names.get("caller") else "one team member"))
    if rule.get("tag"):
        parts.append(f"tagged {rule['tag']}")
    if show_money:
        low, high = rule.get("spend_min_paise"), rule.get("spend_max_paise")
        if low is not None and high is not None:
            parts.append(f"spent {_rupees(low)} to {_rupees(high)}")
        elif low is not None:
            parts.append(f"spent {_rupees(low)} or more")
        elif high is not None:
            parts.append(f"spent {_rupees(high)} or less")
    if rule.get("bought_item_ids"):
        n = len(rule["bought_item_ids"])
        parts.append(f"bought {n} picked {'item' if n == 1 else 'items'}")
    if rule.get("bought_within_days"):
        parts.append(f"bought in the last {rule['bought_within_days']} days")
    if rule.get("added_days"):
        parts.append(f"added in the last {rule['added_days']} days")
    return " · ".join(parts)
