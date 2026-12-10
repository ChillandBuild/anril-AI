"""Reach audiences: who a campaign will really reach, and what it costs.

Used by three places, so they always agree:
  - POST /upload/reach-preview (the confirm step's numbers),
  - routes/upload.py bulk_send + _execute_immediate_send (Send now),
  - services/broadcast_executor.py (scheduled and drip runs).

Two kinds of audience feed the SAME template pipeline (routes/upload.py bulk_send):
  - an uploaded list (the CSV people the page already sends),
  - a Customers group (resolve_group below: a picked group's members, or a rule group's filters).

One skip rule applies to every Reach send (the confirm step, Send now, scheduled and drip runs):
each person gets at most ONE reason, checked in this order (audience_flags + first_skip below):
  1. blocked (leads.blocked_at) -- never sent, whatever was picked;
  2. said stop: leads.opted_out ("all") or a tag opt-out for this campaign's tag or every tag ("tag");
  3. said no to an earlier offer (leads.broadcast_negative_reply_at);
  4. no reply to their last NO_REPLY_AFTER messages (leads.outbound_no_reply_count);
  5. the weekly limit: already got the client's number of Reach campaigns (setting reach_weekly_limit,
     default 2, 1-50) in the current IST week (Sunday 00:00 to Saturday 23:59). ONLY Reach campaign sends
     count: broadcast_recipients rows with send_status 'sent'. Bills, order updates, reminders,
     Auto-Messages, replies and OTP never write those rows.
Reasons 2-5 can be picked on Confirm ("send anyway"). The server stores, on the picked person's lead row,
the reasons they had at that moment (BulkLeadItem.send_anyway); a pick passes over only those, so someone
picked for "said no" who says stop before a scheduled send fires is still skipped.

A skipped person is stored as a broadcast_recipients row with send_status 'opted_out_skip'
(the send_status CHECK has no "skipped" value) and fail_reason 'blocked', 'globally_opted_out',
'tag_opted_out', 'said_no', 'no_reply' or 'weekly_limit'. The classifier in routes/upload.py reads that
fail_reason: said stop counts as an opt-out, the rest as skipped, never as failed.

Phones are compared as digits with the country code (a bare 10-digit number is Indian), so
"+91 98765 43210", "919876543210" and "09876543210" are the same person.
"""
import logging
import re
import time
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.services.wa_identity import address, is_bsuid

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_WEEKLY_LIMIT = 2
MIN_WEEKLY_LIMIT = 1
MAX_WEEKLY_LIMIT = 50
LIMIT_SETTING_KEY = "reach_weekly_limit"   # app_settings row, per tenant
SKIP_WEEKLY = "weekly_limit"
SKIP_MONTHLY = "monthly_limit"             # only READ: older recipient rows carry it
SKIP_BLOCKED = "blocked"
SKIP_SAID_NO = "said_no"
SKIP_NO_REPLY = "no_reply"
SKIP_STOP_ALL = "globally_opted_out"
SKIP_STOP_TAG = "tag_opted_out"
# Skipped on purpose, not an attempt: never failed, never an opt-out. (Said stop is counted as an opt-out.)
SKIP_REASONS = frozenset({SKIP_WEEKLY, SKIP_MONTHLY, SKIP_BLOCKED, SKIP_SAID_NO, SKIP_NO_REPLY})
NOT_PICKED = frozenset({SKIP_SAID_NO, SKIP_NO_REPLY})   # History: "skipped: said no or not replying (not picked)"
# The reasons a sender can pick past on Confirm, in the order they are checked (after blocked).
STOP = "said_stop"
PICKABLE = (STOP, SKIP_SAID_NO, SKIP_NO_REPLY, SKIP_WEEKLY)
NO_REPLY_AFTER = 3   # unanswered Reach / follow-up messages in a row (leads.outbound_no_reply_count)
# A group send is labelled with this in the history's file-name slot (no schema change needed).
GROUP_LABEL_PREFIX = "Group: "

_PAGE = 1000   # PostgREST caps one response at 1000 rows
_CHUNK = 100   # phones per `in.(...)` lookup (each is looked up in two spellings)
_SAVED_BATCH = 5000      # numbers per saved_lead_keys call (~25 ms each, measured 2026-12-09)
MAX_SAVED_CHECK = 100_000   # numbers one "already saved?" check may ask about
# leads.source values that have no WhatsApp number to send a template to.
_NON_WHATSAPP_SOURCES = ("instagram", "facebook", "telegram")
_PHONE_SHAPE = re.compile(r"\+?[\d\s\-().]+")

# How strong each "how they agreed" answer is, for one campaign built from several lists (v9.2 P63: a saved
# group + a notebook scan + a file). Lower = stricter. A number found in two lists keeps the STRICTER answer, so
# "Not sure" (manual) in any list keeps that number out of every list. Empty or any other value counts as 0.
CONSENT_RANK = {"manual": 0, "offline_event": 1, "previous_enquiry": 1, "imported": 1,
                "website_form": 2, "click_to_wa_ad": 2}


# ── consent across lists ─────────────────────────────────────────────────────

def _source(value) -> str:
    return (value or "").strip().lower()


def can_message(source) -> bool:
    """The send pipeline's own rule: a consent is recorded and is not "Not sure" (manual)."""
    s = _source(source)
    return bool(s) and s != "manual"


def consent_rank(source) -> int:
    return CONSENT_RANK.get(_source(source), 0)


def _strictness(source) -> tuple[int, int]:
    """Sort key, lowest = strictest. Within one rank a row that may NOT be messaged (Not sure / none) wins,
    so a past chatter's own consent ("whatsapp", rank 0) never outranks a Not-sure row."""
    return consent_rank(source), 1 if can_message(source) else 0


def _columns(lead) -> int:
    """How many filled columns a row carries (a group row has only Name and Phone, a file row has its CSV columns)."""
    return sum(1 for v in (getattr(lead, "extra_cols", None) or {}).values() if str(v or "").strip())


def strictest_per_number(leads: list, key=None) -> list:
    """One row per phone: the row with the strictest consent (ties: more columns, then the first seen), at the place the number
    first appeared. `leads` are BulkLeadItem rows (.phone, .opt_in_source); `key` normalises a phone (default
    phone_key). Rows whose phone can't be read are kept as they are, for the pipeline's invalid-number handling."""
    key = key or phone_key
    order: list = []   # (phone key or None, row) in first-seen order
    best: dict = {}
    for lead in leads:
        k = key(lead.phone or "")
        if not k:
            order.append((None, lead))
        elif k not in best:
            best[k] = lead
            order.append((k, lead))
        else:
            mine, theirs = _strictness(lead.opt_in_source), _strictness(best[k].opt_in_source)
            # Stricter consent always wins. On a tie, the row with more columns wins (a file row over a group
            # row with only Name/Phone), so the number keeps its file values. Consent strength never changes.
            if mine < theirs or (mine == theirs and _columns(lead) > _columns(best[k])):
                best[k] = lead
    return [best[k] if k else lead for k, lead in order]


def strictest_source(sources: list) -> str:
    """The strictest of several consents (ties: the first seen), for a campaign's own opt_in_source label."""
    out = None
    for s in sources:
        if out is None or _strictness(s) < _strictness(out):
            out = s
    return out or ""


# ── phones ────────────────────────────────────────────────────────────────────

def phone_key(raw) -> str | None:
    """One form per person: digits with the country code, or None when it is not a phone."""
    text = str(raw or "").strip()
    if is_bsuid(text):
        return text   # a WhatsApp ID (a lead with no phone) is its own key
    if not text or not _PHONE_SHAPE.fullmatch(text):
        return None
    digits = re.sub(r"\D", "", text)
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        digits = "91" + digits
    return digits if 8 <= len(digits) <= 15 else None


def _spellings(keys) -> list[str]:
    """Both ways a phone can be stored ("+9198..." is what Reach writes, bare digits are rarer)."""
    out: list[str] = []
    for k in keys:
        out.extend((k,) if is_bsuid(k) else (f"+{k}", k))
    return out


def _split_ids(keys) -> tuple[list[str], list[str]]:
    """(WhatsApp IDs, phone keys) among `keys`."""
    ids = [k for k in keys if is_bsuid(k)]
    return ids, [k for k in keys if not is_bsuid(k)]


def _chunks(items: list, size: int = _CHUNK):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def _paged(build) -> list[dict]:
    """Every row of a query, paged through PostgREST's 1000-row cap. `build` returns a fresh query."""
    rows: list[dict] = []
    while True:
        page = build().order("id").range(len(rows), len(rows) + _PAGE - 1).execute().data or []
        rows.extend(page)
        if len(page) < _PAGE:
            return rows


def saved_keys(db, tenant_id: str, phones) -> set[str]:
    """Phone keys among `phones` that are already one of this client's (not deleted) customers.
    Asks the database about these numbers only (migration 389, the (tenant_id, phone) index), in batches, one
    after another: the cost follows the list, not the customer table, and no answer is cut at 1000 rows."""
    keys = sorted({k for k in (phone_key(p) for p in phones) if k})
    saved: set[str] = set()
    ids, keys = _split_ids(keys)
    for chunk in _chunks(ids):
        rows = (db.table("leads").select("wa_user_id").eq("tenant_id", tenant_id).is_("deleted_at", "null")
                .in_("wa_user_id", chunk).execute().data or [])
        saved.update(r["wa_user_id"] for r in rows if r.get("wa_user_id"))
    for i in range(0, len(keys), _SAVED_BATCH):
        batch = keys[i:i + _SAVED_BATCH]
        saved.update(db.rpc("saved_lead_keys", {"p_tenant_id": tenant_id, "p_keys": batch}).execute().data or [])
    return saved


# ── the week ─────────────────────────────────────────────────────────────────

def _week_start_ist(now: datetime | None = None) -> datetime:
    ist = (now or datetime.now(timezone.utc)).astimezone(IST)
    sunday = ist - timedelta(days=(ist.weekday() + 1) % 7)
    return sunday.replace(hour=0, minute=0, second=0, microsecond=0)


def week_start_utc(now: datetime | None = None) -> datetime:
    """Midnight at the start of the current IST week (Sunday), as a UTC time."""
    return _week_start_ist(now).astimezone(timezone.utc)


def week_range_ist(now: datetime | None = None) -> tuple[str, str]:
    """("YYYY-MM-DD" Sunday, "YYYY-MM-DD" Saturday) of the current IST week."""
    start = _week_start_ist(now)
    return start.date().isoformat(), (start + timedelta(days=6)).date().isoformat()


def weekly_counts(db, tenant_id: str, keys, *, now: datetime | None = None,
                  exclude_broadcast_id: str | None = None) -> dict[str, int]:
    """phone key -> how many DIFFERENT Reach campaigns sent to that person this IST week.
    `exclude_broadcast_id` leaves out the campaign being run right now (a resumed run must not
    count its own earlier sends against its own people)."""
    since = week_start_utc(now).isoformat()
    seen: dict[str, set[str]] = {}
    for chunk in _chunks(sorted(set(keys))):
        forms = _spellings(chunk)

        def build(forms=forms):
            return (db.table("broadcast_recipients").select("id,phone,broadcast_id")
                    .eq("tenant_id", tenant_id).eq("send_status", "sent")
                    .gte("created_at", since).in_("phone", forms))

        for row in _paged(build):
            key = phone_key(row.get("phone"))
            bid = str(row.get("broadcast_id") or "")
            if key and bid and bid != str(exclude_broadcast_id or ""):
                seen.setdefault(key, set()).add(bid)
    return {k: len(v) for k, v in seen.items()}


def weekly_limit(db, tenant_id: str) -> int:
    """The client's saved weekly number; anything missing, broken or out of range is the default."""
    try:
        rows = (db.table("app_settings").select("value").eq("tenant_id", tenant_id)
                .eq("key", LIMIT_SETTING_KEY).limit(1).execute().data or [])
    except Exception as exc:
        logger.warning("Reach: weekly-limit lookup failed, using %s: %s", DEFAULT_WEEKLY_LIMIT, exc)
        return DEFAULT_WEEKLY_LIMIT
    try:
        value = int(str(rows[0].get("value")).strip()) if rows else DEFAULT_WEEKLY_LIMIT
    except (TypeError, ValueError):
        return DEFAULT_WEEKLY_LIMIT
    return value if MIN_WEEKLY_LIMIT <= value <= MAX_WEEKLY_LIMIT else DEFAULT_WEEKLY_LIMIT


def save_weekly_limit(db, tenant_id: str, value: int) -> int:
    """Save the client's weekly number (1-50). Raises ValueError outside that range."""
    if not isinstance(value, int) or isinstance(value, bool) or not MIN_WEEKLY_LIMIT <= value <= MAX_WEEKLY_LIMIT:
        raise ValueError(f"The weekly limit must be a whole number from {MIN_WEEKLY_LIMIT} to {MAX_WEEKLY_LIMIT}.")
    db.table("app_settings").upsert(
        {"tenant_id": tenant_id, "key": LIMIT_SETTING_KEY, "value": str(value), "is_secret": False},
        on_conflict="tenant_id,key").execute()
    return value


# ── who is blocked, who said stop, who is on a tag opt-out ───────────────────

def _lead_flags(db, tenant_id: str, keys) -> dict[str, dict]:
    """phone key -> the lead's name / blocked_at / opted_out / negative-reply / no-reply flags (tenant's own, not deleted)."""
    flags: dict[str, dict] = {}
    cols = "id,phone,wa_user_id,name,opted_out,blocked_at,broadcast_negative_reply_at,outbound_no_reply_count"
    ids, phones = _split_ids(sorted(set(keys)))
    for chunk in _chunks(phones):
        forms = _spellings(chunk)

        def build(forms=forms):
            return (db.table("leads").select(cols)
                    .eq("tenant_id", tenant_id).is_("deleted_at", "null").in_("phone", forms))

        for row in _paged(build):
            key = phone_key(row.get("phone"))
            if key:
                flags[key] = row
    for chunk in _chunks(ids):
        def build_ids(chunk=chunk):
            return (db.table("leads").select(cols)
                    .eq("tenant_id", tenant_id).is_("deleted_at", "null").in_("wa_user_id", chunk))

        for row in _paged(build_ids):
            if row.get("wa_user_id"):
                flags[row["wa_user_id"]] = row
    return flags


def _tag_opted_out_keys(db, tenant_id: str, keys, tag_id: str | None) -> set[str]:
    """People who opted out of this broadcast tag (or of every tag). Raises on a lookup error (fails closed, like
    the said-stop lookup): a database blip must never send to someone who opted out."""
    out: set[str] = set()
    ids, phones = _split_ids(sorted(set(keys)))
    # (column to match, the forms to match, how a joined lead maps back to its key)
    lookups = [("phone", _spellings(c), lambda lead: phone_key(lead.get("phone"))) for c in _chunks(phones)]
    lookups += [("wa_user_id", c, lambda lead: lead.get("wa_user_id")) for c in _chunks(ids)]
    for column, forms, key_of in lookups:
        select = f"leads!inner({column})"
        if tag_id:
            rows = (db.table("lead_tag_opt_outs").select(select)
                    .eq("tenant_id", tenant_id).eq("tag_id", tag_id).in_(f"leads.{column}", forms).execute().data or [])
            out.update(k for r in rows if r.get("leads") and (k := key_of(r["leads"])))
        rows = (db.table("lead_tag_opt_outs").select(select)
                .eq("tenant_id", tenant_id).is_("tag_id", "null").in_(f"leads.{column}", forms).execute().data or [])
        out.update(k for r in rows if r.get("leads") and (k := key_of(r["leads"])))
    return out


def audience_flags(db, tenant_id: str, keys, *, tag_id: str | None = None, now: datetime | None = None,
                   exclude_broadcast_id: str | None = None) -> dict[str, dict]:
    """phone key -> {"name", "blocked", "reasons"} for each of `keys`. "reasons" holds every pickable reason the
    person has right now, in check order (PICKABLE), each with what the confirm step shows: said_stop "all" or
    "tag", said_no the time they said no, no_reply the unanswered count, weekly_limit this week's count.

    The lead lookup fails CLOSED (it raises): nobody who said stop is ever sent to because a read failed.
    The weekly-limit lookup fails open (a warning, and that rule is not applied), as before. Two campaigns
    that start at the same moment can each see the old weekly count; that is accepted."""
    keys = set(keys)
    if not keys:
        return {}
    flags = _lead_flags(db, tenant_id, keys)
    tag_stop = _tag_opted_out_keys(db, tenant_id, keys, tag_id)
    blocked = {k for k in keys if (flags.get(k) or {}).get("blocked_at")}
    limit, counts = None, {}
    try:
        limit = weekly_limit(db, tenant_id)
        if keys - blocked:
            counts = weekly_counts(db, tenant_id, keys - blocked, now=now, exclude_broadcast_id=exclude_broadcast_id)
    except Exception as exc:
        logger.warning("Reach: weekly-limit lookup failed, sending without the limit: %s", exc)
        limit = None
    out: dict[str, dict] = {}
    for key in keys:
        lead = flags.get(key) or {}
        reasons: dict = {}
        if lead.get("opted_out") or key in tag_stop:
            reasons[STOP] = "all" if lead.get("opted_out") else "tag"
        if lead.get("broadcast_negative_reply_at"):
            reasons[SKIP_SAID_NO] = lead["broadcast_negative_reply_at"]
        if (lead.get("outbound_no_reply_count") or 0) >= NO_REPLY_AFTER:
            reasons[SKIP_NO_REPLY] = lead["outbound_no_reply_count"]
        if limit is not None and counts.get(key, 0) >= limit:
            reasons[SKIP_WEEKLY] = counts[key]
        out[key] = {"name": lead.get("name"), "blocked": key in blocked, "reasons": reasons}
    return out


def first_skip(flag: dict, picked=frozenset()) -> str | None:
    """The fail_reason this person is skipped for, or None to send. Blocked always wins; picked reasons are passed over."""
    if flag["blocked"]:
        return SKIP_BLOCKED
    for reason, detail in flag["reasons"].items():
        if reason not in picked:
            if reason == STOP:
                return SKIP_STOP_ALL if detail == "all" else SKIP_STOP_TAG
            return reason
    return None


def send_time_skips(db, tenant_id: str, phones, *, tag_id: str | None = None, send_anyway: dict | None = None,
                    now: datetime | None = None, exclude_broadcast_id: str | None = None) -> dict[str, str]:
    """phone key -> fail_reason, for the people among `phones` who must be skipped. Read ONCE when a campaign starts.
    send_anyway: phone key -> the reasons picked on Confirm for that person (stored_picks)."""
    keys = {k for k in (phone_key(p) for p in phones) if k}
    picks = send_anyway or {}
    try:
        flags = audience_flags(db, tenant_id, keys, tag_id=tag_id, now=now, exclude_broadcast_id=exclude_broadcast_id)
    except Exception as exc:
        # One retry: a single database blip must not fail a whole scheduled campaign. A second error raises.
        logger.warning("Reach: skip lookup failed, retrying once: %s", exc)
        time.sleep(1)
        flags = audience_flags(db, tenant_id, keys, tag_id=tag_id, now=now, exclude_broadcast_id=exclude_broadcast_id)
    return {k: reason for k, f in flags.items() if (reason := first_skip(f, picks.get(k, ())))}


def skip_counter(fail_reason: str) -> str:
    """Which campaign result counter a skip adds to: skipped_blocked, opted_out_skipped (said stop),
    skipped_not_picked (said no / not replying) or skipped_weekly_limit."""
    if fail_reason == SKIP_BLOCKED:
        return "skipped_blocked"
    if fail_reason in (SKIP_STOP_ALL, SKIP_STOP_TAG):
        return "opted_out_skipped"
    return "skipped_not_picked" if fail_reason in NOT_PICKED else "skipped_weekly_limit"


def stored_picks(leads) -> dict[str, set[str]]:
    """phone key -> the reasons picked on Confirm, from campaign rows (dicts or BulkLeadItem). Rows stored before
    2026-12 carry send_over_limit instead, which was a weekly-limit pick."""
    out: dict[str, set[str]] = {}
    for lead in leads:
        row = lead if isinstance(lead, dict) else lead.model_dump()
        picks = set(row.get("send_anyway") or [])
        if row.get("send_over_limit"):
            picks.add(SKIP_WEEKLY)
        key = phone_key(row.get("phone"))
        if key and picks:
            out[key] = picks
    return out


# ── the confirm step ─────────────────────────────────────────────────────────

def cost_for(count: int) -> dict:
    """What Meta charges for `count` marketing messages, before GST. The rate is ONE setting
    (META_MARKETING_RATE_INR in app/config.py); the frontend never hard-codes it."""
    rate = float(settings.meta_marketing_rate_inr)
    return {"rate_inr": rate, "cost_inr": round(max(0, count) * rate, 2)}


def classify_people(db, tenant_id: str, people: list[dict], *, tag_id: str | None = None,
                    now: datetime | None = None) -> dict:
    """Sort people into who will get the campaign and why the rest will not.

    people: [{"phone": raw, "opted_in": bool, "name": optional}]. Each person lands in ONE bucket: no_opt_in, then the
    skip rule's first reason (blocked, said_stop, negative_reply, no_reply, over_cap), else will_get. Numbers that are
    not phones are `invalid`; repeated phones count once. left_out_people lists everyone who can be picked (one row per
    person, every reason they have), first reason first.
    """
    seen: dict[str, bool] = {}
    names: dict[str, str | None] = {}
    invalid = 0
    for p in people:
        key = phone_key(p.get("phone"))
        if not key:
            invalid += 1
        elif key not in seen:
            seen[key] = bool(p.get("opted_in"))
            names[key] = p.get("name")
    flags = audience_flags(db, tenant_id, {k for k, ok in seen.items() if ok}, tag_id=tag_id, now=now)
    bucket = {STOP: "said_stop", SKIP_SAID_NO: "negative_reply", SKIP_NO_REPLY: "no_reply", SKIP_WEEKLY: "over_cap"}
    out = {"total": len(seen), "invalid": invalid, "no_opt_in": 0, "blocked": 0, "said_stop": 0,
           "negative_reply": 0, "no_reply": 0, "over_cap": 0, "will_get": 0,
           "left_out_people": [], "weekly_limit": weekly_limit(db, tenant_id)}
    for key, opted_in in seen.items():
        if not opted_in:
            out["no_opt_in"] += 1
            continue
        flag = flags[key]
        if flag["blocked"]:
            out["blocked"] += 1
        elif not flag["reasons"]:
            out["will_get"] += 1
        else:
            out[bucket[next(iter(flag["reasons"]))]] += 1
            out["left_out_people"].append({"phone": key, "name": flag["name"] or names.get(key) or None,
                                           "reasons": flag["reasons"]})
    order = {reason: i for i, reason in enumerate(PICKABLE)}
    out["left_out_people"].sort(key=lambda p: (order[next(iter(p["reasons"]))], p["phone"]))
    return out


def preview_numbers(db, tenant_id: str, people: list[dict], **kwargs) -> dict:
    """classify_people plus the weekly limit, the week, and the Meta cost line for the "will get it" people."""
    out = classify_people(db, tenant_id, people, **kwargs)
    out["week_start"], out["week_end"] = week_range_ist(kwargs.get("now"))
    out.update(cost_for(out["will_get"]))
    return out


# ── a Customers group as an audience ─────────────────────────────────────────

class GroupNotFound(Exception):
    """The group does not exist for this tenant (another tenant's group reads as missing)."""


def resolve_group(db, ctx: dict, group_id: str, with_phones: bool = False, include_stopped: bool = False) -> dict:
    """The people of one Customers group, ready for the Reach pipeline.

    Members come from the SAME code the Customers page uses (routes/leads.py _filtered_leads_query):
    a picked group's members, or a rule group's saved filters (services/group_rules.py).
    Already left out there: deleted leads and WhatsApp-undeliverable numbers.
    Said-stop people (leads.opted_out) are counted but not returned -- unless include_stopped (Reach, where the
    sender can pick them on Confirm): then they are ordinary people and "stopped" is 0.

    Returns {"group": {id, name, kind}, "members": N, "stopped": N, "no_whatsapp": N,
             "people": [{lead_id, phone, name, source, opt_in_source, opted_in}]}.
    "members" = everyone the Groups table counts (the people plus said-stop plus those with no number).
    with_phones=True (a group plus a list, v9.2 P63) also returns "no_whatsapp_phones": the raw phones of the
    members with no WhatsApp number, so a repeat in a list is counted once and never re-saved as an upload.
    """
    from app.routes.leads import LeadFilters, _fetch_all, _filtered_leads_query  # local: routes import services

    tenant_id = ctx["tenant_id"]
    rows = (db.table("customer_groups").select("id,name,kind").eq("id", group_id)
            .eq("tenant_id", tenant_id).limit(1).execute().data or [])
    if not rows:
        raise GroupNotFound(group_id)
    group = rows[0]
    filters = LeadFilters(group_id=str(group["id"]))
    columns = "id,name,phone,wa_user_id,source,opt_in_source"
    memo: dict = {}
    live_query = _filtered_leads_query(db, ctx, filters, columns=columns, memo=memo, include_opted_out=include_stopped)
    live = _fetch_all(lambda: _filtered_leads_query(db, ctx, filters, columns=columns, memo=memo,
                                                    include_opted_out=include_stopped),
                      order_by=("created_at", "id")) if live_query is not None else []
    stop_query = None if include_stopped else _filtered_leads_query(
        db, ctx, filters, columns="id", count="exact", memo=memo, opted_out_only=True)
    stopped = (stop_query.limit(1).execute().count or 0) if stop_query is not None else 0

    people: list[dict] = []
    no_whatsapp = 0
    no_whatsapp_phones: list[str] = []
    for lead in live:
        key = phone_key(address(lead))
        if not key or (lead.get("source") or "") in _NON_WHATSAPP_SOURCES:
            no_whatsapp += 1
            if lead.get("phone"):
                no_whatsapp_phones.append(lead["phone"])
            continue
        source = (lead.get("opt_in_source") or "").strip()
        people.append({
            "lead_id": lead["id"], "phone": key if is_bsuid(key) else f"+{key}", "name": lead.get("name"),
            "source": lead.get("source"), "opt_in_source": source,
            "opted_in": bool(source) and source.lower() != "manual",
        })
    out = {
        "group": {"id": str(group["id"]), "name": group.get("name") or "", "kind": group.get("kind") or "picked"},
        "members": len(live) + stopped, "stopped": stopped, "no_whatsapp": no_whatsapp, "people": people,
    }
    if with_phones:
        out["no_whatsapp_phones"] = no_whatsapp_phones
    return out
