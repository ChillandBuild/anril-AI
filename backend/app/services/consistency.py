"""One story for Anril: find where the Description (its handover section included),
knowledge files and products disagree with the Services page (packages, prices, details to
collect), and propose a fix for each.

Why: Anril reads every source before each reply. When the Description says "starts from
₹29, buy in the app, never ask for date of birth" while the Services page sells ₹49 and ₹99
in chat and needs the date of birth, the model has to pick a side on every message. The reply
path already settles it (deal_engine's SOURCE OF TRUTH rule and the price guard), but the
client should see and fix the contradiction, not rely on the tie-break.

Two layers:
- deterministic checks that cannot be argued with: a rupee figure the business does not
  charge, "never ask for X" when X is a required detail, a handover sentence that sends
  people elsewhere;
- one model pass for the rest (e.g. "everything happens in the app"), kept only when the
  quoted text really is in the source it names and the proposed fix adds no new number or link.

The Services page is always the side that wins; a fix edits the other source. Nothing is
changed until the client accepts a fix (apply_fix).

Also the guard for everything else Anril reads (Task 10 of the knowledge rework): the business
phone, the open hours and rupee figures inside Situations get plain-rule checks, and the one model
pass also compares Profile vs file, file vs file and Situation vs a Profile never-rule. Those
"pair" issues have no winning side, so the client picks the line to keep (apply_fix keep="a"/"b")
and the other line is rewritten to match. Informational only: nothing here changes a reply or
blocks a save, and a failed check never raises out of a save.
"""
import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from typing import Literal

from app.config_dynamic import get_setting, invalidate_cache, save_setting
from app.services import deal_engine
from app.services import business_profile
from app.services.business_profile import get_handover_line
from app.services.description_diff import lines_of, normalize
from app.services import knowledge_docs
from app.services import open_hours
from app.services.llm_json import llm_json

logger = logging.getLogger(__name__)

REPORT_KEY = "consistency_report"
TRUTH = "Services page"
_PURPOSE = "consistency_check"
_DOC_TEXT_BUDGET = 24_000
_LINE_MAX = 1_000
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

# A price, link, email or number the model wrote that the source never had is the failure these
# checks exist to catch. Plain regexes, no AI. (Moved here from the sort pipeline's helpers.)
_URL_RE = re.compile(r"https?://[^\s)>\]\"']+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")


def _critical_tokens(text: str | None) -> set[str]:
    """Every URL, email and number in the text. Numbers cover prices ("₹29" -> "29"),
    phone numbers and counts. Thousands separators are dropped so "1,10,000" and
    "110000" compare equal; emails compare case-insensitively."""
    text = text or ""
    urls = {u.rstrip(".,;:!?") for u in _URL_RE.findall(text)}
    rest = _URL_RE.sub(" ", text)
    emails = {e.lower() for e in _EMAIL_RE.findall(rest)}
    rest = _EMAIL_RE.sub(" ", rest)
    numbers = {n.replace(",", "") for n in _NUMBER_RE.findall(rest)}
    return urls | emails | numbers


def _unverified_tokens(candidate: str | None, *sources: str | None) -> set[str]:
    """Tokens in the candidate that appear in none of the sources."""
    known: set[str] = set()
    for source in sources:
        known |= _critical_tokens(source)
    return _critical_tokens(candidate) - known

# "Do not ask for DOB outside a booking" already allows asking for it when they book.
_BOOKING_EXCEPTION_RE = re.compile(
    r"\b(outside|unless|except|other than|apart from|until|only when|only if)\b[^.\n]{0,40}"
    r"\b(book\w*|order\w*|pay\w*|consultation|purchase\w*|buy\w*)",
    re.IGNORECASE,
)
_NEVER_ASK_RE = re.compile(
    r"\b(never|don'?t|do not|must not|should not|no need to)\b[^.\n]{0,40}\b(ask|request|collect|take|get)\b",
    re.IGNORECASE,
)
# What a customer is told to do instead of talking to the team in this chat.
_ELSEWHERE_RE = re.compile(
    r"\b(app|support option|support team|helpdesk|help desk|website|email|e-mail|call us|call)\b|\d{7,}",
    re.IGNORECASE,
)
# Signing up is not buying: a free app's HOW CUSTOMERS BUY step can be "register on our website"
# (kelirsm, 2026-12-04), which the model once rewrote around a stray ₹100 catalogue item.
_SIGN_UP_RE = re.compile(
    r"\b(regist\w*|sign(?:ing|s|ed)?[ -]?up|log(?:ging|s|ged)?[ -]?in|download\w*|install\w*|create (?:an|your) account)\b",
    re.IGNORECASE,
)
# Buying or paying, in English, Tanglish and Tamil script (Tamil words have no \b: vowel signs
# are not \w in Python, so a word boundary would split them).
_BUY_RE = re.compile(
    r"₹|பணம்|கட்டண|செலுத்த|வாங்க|ரூபா|\b(?:rs|inr)\.?\s*\d|"
    r"\b(buy\w*|bought|purchas\w*|pay\w*|order\w*|book\w*|price\w*|cost\w*|fees?|checkout|subscri\w*|"
    r"rs|inr|rupees?|panam|kaasu|kattu\w*|vang\w*|vaang\w*|rubai|roobai)\b",
    re.IGNORECASE,
)
# Reaching a person somewhere else is a contradiction even on a sign-up line.
_CONTACT_RE = re.compile(r"\b(talk\w*|chat\w*|speak\w*|contact\w*|reach\w*|call\w*|messag\w*|whatsapp)\b", re.IGNORECASE)
_FIELD_SYNONYMS = (
    ("date of birth", "dob", "birth date", "birthday"),
    ("time of birth", "tob", "birth time"),
    ("place of birth", "pob", "birth place", "birthplace"),
)


# ─── Sources ──────────────────────────────────────────────────────────────────

_SITUATION_CAP = 300


def gather(db, tenant_id: str) -> dict:
    """Everything Anril reads about what this business sells, says and promises."""
    from app.services import intake

    config = intake.get_intake_config(tenant_id, db=db)
    catalog = (
        db.table("catalog_items").select("name,price_paise").eq("tenant_id", tenant_id).eq("status", "ready").execute()
    ).data or []
    hours_cfg = _read_hours(db, tenant_id)
    return {
        "description": (get_setting("business_description", tenant_id=tenant_id) or "").strip(),
        "handover_line": get_handover_line(tenant_id),
        "config": config,
        "selling": deal_engine.is_enabled(config),
        "catalog": catalog,
        "documents": _documents(db, tenant_id),
        "situations": _situations(db, tenant_id),
        "phone": _business_phone(db, tenant_id),
        "hours_cfg": hours_cfg,
        "hours": open_hours.summary(hours_cfg) if hours_cfg else "",
    }


def _situations(db, tenant_id: str) -> list[dict]:
    """The tenant's Situations (ai_teach_items of kind "answer": prompt = WHEN, reply = DO)."""
    try:
        rows = (
            db.table("ai_teach_items").select("id,prompt,reply").eq("tenant_id", tenant_id).eq("kind", "answer")
            .order("id").limit(_SITUATION_CAP).execute()
        ).data
    except Exception:
        logger.warning("consistency: could not read situations for tenant %s", tenant_id, exc_info=True)
        return []
    out = []
    for row in rows if isinstance(rows, list) else []:
        when, do = str(row.get("prompt") or "").strip(), str(row.get("reply") or "").strip()
        if row.get("id") and when and do:
            out.append({"id": str(row["id"]), "when": when, "do": do})
    return out


def _business_phone(db, tenant_id: str) -> str | None:
    from app.services import business_details

    try:
        phone = (business_details.get_business_details(tenant_id, db) or {}).get("phone")
    except Exception:
        logger.warning("consistency: could not read the business phone for tenant %s", tenant_id, exc_info=True)
        return None
    return str(phone).strip() or None if isinstance(phone, (str, int)) else None


def _read_hours(db, tenant_id: str) -> dict | None:
    cfg = open_hours.read(db, tenant_id)  # never raises: an unreadable setting is "not set"
    return cfg if isinstance(cfg, dict) and cfg.get("set") else None


def _documents(db, tenant_id: str) -> list[dict]:
    """name, id and the text Anril looks up for every indexed file. Every file is editable: the
    text is full_text, or the chunks for a file uploaded before full_text was kept."""
    rows = (
        db.table("knowledge_documents").select("id,name,full_text,status")
        .eq("tenant_id", tenant_id).eq("status", "indexed").execute()
    ).data or []
    docs, budget = [], _DOC_TEXT_BUDGET
    for row in rows:
        text = (row.get("full_text") or "").strip() or _chunk_text(db, tenant_id, row["id"])
        if not text or len(text) > budget:
            continue
        budget -= len(text)
        docs.append({"id": row["id"], "name": row["name"], "text": text, "editable": True})
    return docs


def _chunk_text(db, tenant_id: str, document_id: str) -> str:
    """A file uploaded before auto-sort is served from its chunks, not full_text."""
    rows = (
        db.table("knowledge_chunks").select("content,chunk_index")
        .eq("tenant_id", tenant_id).eq("document_id", document_id).order("chunk_index").execute()
    ).data or []
    return "\n".join((r.get("content") or "").strip() for r in rows).strip()


def fingerprint(src: dict) -> str:
    payload = json.dumps(
        [src["description"], src["handover_line"], src["config"], src["catalog"],
         [(d["id"], d["text"]) for d in src["documents"]],
         [(c["id"], c["when"], c["do"]) for c in src.get("situations") or []],
         src.get("phone"), src.get("hours_cfg")],
        sort_keys=True, default=str, ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _truth_prices(src: dict) -> set[float]:
    prices = deal_engine.allowed_prices(src["config"]) if src["selling"] else set()
    return prices | {(c.get("price_paise") or 0) / 100 for c in src["catalog"] if c.get("price_paise")}


def _rupees(value: float) -> str:
    return f"₹{int(value)}" if value == int(value) else f"₹{value:.2f}"


def services_summary(src: dict) -> str:
    """The Services page in words, for the model and for the client-facing 'truth' text."""
    lines = []
    if src["selling"]:
        from app.services import intake
        for leaf in deal_engine._leaves(intake.normalize_packages(src["config"])):
            lines.append(f"- {leaf['name']}: {_rupees(leaf['amount_paise'] / 100)}, sold and paid for in this chat")
        fields = src["config"].get("fields") or []
        if fields:
            lines.append("- Details collected before payment: " + ", ".join(f["label"] for f in fields))
    for item in src["catalog"]:
        if item.get("price_paise"):
            lines.append(f"- Product {item['name']}: {_rupees(item['price_paise'] / 100)}")
    return "\n".join(lines)


# ─── Deterministic checks ─────────────────────────────────────────────────────

def _sources(src: dict):
    """(where, document id, document name, editable, text) for every text Anril reads. For a
    Situation the id is the card's and the name is its WHEN line."""
    yield "description", None, None, True, src["description"]
    for doc in src["documents"]:
        yield "knowledge", doc["id"], doc["name"], doc["editable"], doc["text"]
    for card in src.get("situations") or []:
        yield "situation", card["id"], card["when"], True, card["do"]


def _sentences(text: str):
    """Each sentence of each line: a Description line can be a whole paragraph, and a fix
    should change the one sentence that is wrong, not rewrite the paragraph."""
    for line in lines_of(text):
        for sentence in _SENTENCE_SPLIT_RE.split(line.strip()):
            if sentence.strip():
                yield sentence.strip()


def _issue(kind: str, where: str, doc_id, doc_name, editable: bool, line: str, topic: str, truth: str) -> dict:
    return {
        "kind": kind, "where": where, "document_id": doc_id, "document_name": doc_name,
        "editable": editable, "quote": line.strip()[:_LINE_MAX], "topic": topic, "truth": truth,
        "proposed": None,
    }


def price_issues(src: dict) -> list[dict]:
    allowed = _truth_prices(src)
    if not allowed:
        return []
    out = []
    for where, doc_id, name, editable, text in _sources(src):
        for line in _sentences(text):
            found = {deal_engine._to_float(a) for a in deal_engine._AMOUNT_BEFORE_RE.findall(line)}
            found |= {deal_engine._to_float(a) for a in deal_engine._AMOUNT_AFTER_RE.findall(line)}
            unknown = sorted(found - allowed)
            if unknown:
                figures = ", ".join(_rupees(v) for v in unknown)
                out.append(_issue(
                    "price", where, doc_id, name, editable, line, f"Price {figures} is not on your {TRUTH}",
                    "Prices on your Services page: " + ", ".join(_rupees(v) for v in sorted(allowed)[:8]),
                ))
    return out


def _field_terms(field: dict) -> tuple[str, ...]:
    """The words a description would use for this detail: its label, its key, and the
    common short forms when it is a birth detail ("DOB" for "Date of birth")."""
    label = (field.get("label") or "").strip().lower()
    terms = {label, (field.get("key") or "").replace("_", " ").strip().lower()}
    for group in _FIELD_SYNONYMS:
        if any(word in label for word in group):
            terms |= set(group)
    return tuple(t for t in terms if len(t) >= 3)


def never_ask_issues(src: dict) -> list[dict]:
    fields = (src["config"].get("fields") or []) if src["selling"] else []
    out = []
    for field in fields:
        terms = _field_terms(field)
        pattern = re.compile(r"\b(" + "|".join(re.escape(t) for t in terms) + r")\b", re.IGNORECASE)
        for where, doc_id, name, editable, text in _sources(src):
            for line in _sentences(text):
                if _NEVER_ASK_RE.search(line) and pattern.search(line) and not _BOOKING_EXCEPTION_RE.search(line):
                    out.append(_issue(
                        "required_detail", where, doc_id, name, editable, line,
                        f"Says not to ask for {field['label']}, but your {TRUTH} needs it before payment",
                        f"{field['label']} is collected before the payment link is sent",
                    ))
    return out


def handover_issues(src: dict) -> list[dict]:
    """The handover wording is the 8th Description section, so a bad sentence in it is a
    Description issue and the ordinary Description fix edits it. A line still in the old
    setting (no 8th heading yet) is not in the Description, so there is nothing a fix
    could edit: it raises no issue until the data step moves it."""
    out = []
    for sentence in _sentences(src["handover_line"]):
        if not _ELSEWHERE_RE.search(sentence):
            continue
        quote = _line_in(src["description"], sentence)
        if not quote:
            continue
        out.append(_issue(
            "handover", "description", None, None, True, quote,
            "Your handover line sends customers elsewhere, but Anril alerts your team to reply in this chat",
            "When Anril brings a person in, your team is alerted in the inbox and replies here",
        ))
    return out


# An Indian mobile: 10 digits starting 6-9, any single space or dash inside, optional +91 / 91 / 0
# in front. Landline: a 0, an STD code, then the number, 10 digits once the 0 is dropped.
_MOBILE_RE = re.compile(r"(?<![\d.,₹])(?:\+?91[\s-]?|0[\s-]?)?[6-9]\d(?:[\s-]?\d){8}(?!\d)")
_LANDLINE_RE = re.compile(r"(?<![\d.,₹])0\d{2,4}[\s-]?\d{3,4}[\s-]?\d{3,4}(?!\d)")
_FOREIGN_CODE_RE = re.compile(r"\+(?!91)\d{1,3}[\s-]?$")


def normalize_phone(text: str | None) -> str:
    """Digits only, with a leading +91 / 91 or 0 dropped: every way of writing one number compares equal."""
    digits = re.sub(r"\D", "", str(text or ""))
    if len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        return digits[1:]
    return digits


def _phones_in(line: str) -> list[tuple[str, str]]:
    """(text as written, normalised) for each Indian number in the line."""
    found: list[tuple[int, str]] = []
    for pattern in (_MOBILE_RE, _LANDLINE_RE):
        for m in pattern.finditer(line):
            if _FOREIGN_CODE_RE.search(line[max(0, m.start() - 6):m.start()]):
                continue  # "+44 7911 123456" belongs to another country
            found.append((m.start(), m.group().strip()))
    out, seen_end = [], -1
    for start, text in sorted(found):
        if start >= seen_end:
            norm = normalize_phone(text)
            if len(norm) == 10:
                out.append((text, norm))
            seen_end = start + len(text)
    return out


def phone_issues(src: dict) -> list[dict]:
    """A phone number in the Profile, a Situation or a file that is not the Business details
    phone. Nothing to compare while no phone is set."""
    phone = (src.get("phone") or "").strip()
    wanted = normalize_phone(phone)
    if len(wanted) < 10:
        return []
    out = []
    for where, doc_id, name, editable, text in _sources(src):
        for line in _sentences(text):
            if not any(norm != wanted for _, norm in _phones_in(line)):
                continue
            # Flag only: a 10-digit number may be a UPI id, an order id or a branch line, so there is
            # no safe rewrite. The client edits the line themselves.
            out.append(_issue("phone", where, doc_id, name, editable, line, "Phone number", f"Business details phone: {phone}"))
    return out


# A day-time range: "10 AM-6 PM", "10am to 6pm", "9:30 am to 7 pm", "9 to 5". A am/pm on one side only
# ("10-6pm") is read the usual way: the closing time is the afternoon.
# am/pm only counts when the letters end the word: "11 amazing", "3 amenities", "5 pmt" are not times.
_MERIDIEM = r"[ap]\.?m(?![a-z])"
_CLOCK = rf"(\d{{1,2}})(?::(\d{{2}}))?\s*({_MERIDIEM}\.?)?"
_RANGE_UNITS = (
    r"(?:(?:working|business)\s+)?(?:days?|weeks?|months?|years?|hours?|hrs?|mins?|minutes?|%|km|kg"
    r"|people|persons?|members?|pax|guests?|kids?|children|students?|seats?)"
)
# After the second clock: never the start of a longer number or date. The unit check ("5 to 7 days",
# "2 to 3 guests") only applies when the second clock has no am/pm (group 6): "5pm guests" is a time.
# Without that, the regex would backtrack, give back the am/pm ("9am-5" + "pm guests") and the rewrite
# would read "6 PMpm". So with no am/pm, the next thing may not be an am/pm either: a span never ends
# mid-clock. Minutes cannot be given back either: "5" before ":30" fails the first check.
_HOURS_RE = re.compile(
    rf"(?<![\d:/.-]){_CLOCK}\s*(?:-|–|—|to|till|until)\s*{_CLOCK}"
    rf"(?![\d:]|[-/.]\d)(?(6)|(?!\s*{_MERIDIEM}|\s*{_RANGE_UNITS}))",
    re.IGNORECASE,
)
# "5 to 7 days" is not opening hours: a range written with no am/pm and no minutes needs a word that
# says the sentence is about opening times (an explicit "7am-8am" alone is a class or a pickup).
# "working" alone is not here ("We are working with 2 to 3 people"): only "working hours" (via hours) and
# "working time(s)". "available" is a word for the rewrite and, beside an explicit time, for the flag.
_OPENING_WORDS = r"open|opens|opening|opened|close|closes|closed|closing|hours?|timings?|working times?|available"
# A word that only says the sentence is about times: enough to flag a wrong range, never enough to rewrite it.
_HOURS_WORD_RE = re.compile(
    rf"\b(?:{_OPENING_WORDS.replace('|available', '')}|daily|everyday|every day|"
    r"weekdays?|weekends?|"
    r"mon(?:day)?s?|tue(?:s|sday)?s?|wed(?:nesday)?s?|thu(?:r|rs|rsday)?s?|fri(?:day)?s?|sat(?:urday)?s?|sun(?:day)?s?)\b",
    re.IGNORECASE,
)


_AVAILABLE_RE = re.compile(r"\bavailable\b", re.IGNORECASE)
_OPENING_WORD_RE = re.compile(rf"\b(?:{_OPENING_WORDS})\b", re.IGNORECASE)
_MERIDIEM_END_RE = re.compile(r"\b[ap]\.m\.$", re.IGNORECASE)
# An AM/PM we wrote with a letter straight after it ("6 PMpmx"): case-sensitive, it is our own capitals.
_GLUED_MERIDIEM_RE = re.compile(r"[AP]M[A-Za-z]")


def _hours_sentences(text: str):
    """_sentences, but "5 p.m. daily" stays one sentence: a "p.m." full stop followed by a lowercase
    word is not the end of a sentence. A merged sentence is the original slice of the source line, with
    its own spacing, so the quote can still be found and replaced in the text."""
    out: list[str] = []
    for line in lines_of(text):
        stripped = line.strip()
        spans, start = [], 0
        for sep in _SENTENCE_SPLIT_RE.finditer(stripped):
            spans.append((start, sep.start()))
            start = sep.end()
        spans.append((start, len(stripped)))
        merged: list[tuple[int, int]] = []
        for begin, end in spans:
            if begin == end:
                continue
            if merged and _MERIDIEM_END_RE.search(stripped[merged[-1][0]:merged[-1][1]]) and stripped[begin].islower():
                merged[-1] = (merged[-1][0], end)
            else:
                merged.append((begin, end))
        out.extend(stripped[begin:end] for begin, end in merged)
    return out


def _minutes(hour: str, minute: str | None, meridiem: str | None) -> int | None:
    h, m = int(hour), int(minute or 0)
    if m > 59 or h > 24 or (meridiem and not 1 <= h <= 12):
        return None
    if meridiem:
        h = h % 12 + (12 if meridiem.lower().startswith("p") else 0)
    return h * 60 + m


def _explicit_time(m: re.Match) -> bool:
    """True when the matched range carries minutes or am/pm on either side."""
    return any(m.group(i) for i in (2, 3, 5, 6))


def _range_minutes(m: re.Match) -> tuple[int, int] | None:
    h1, mi1, ap1, h2, mi2, ap2 = m.groups()
    # "9 to 5pm" / "10-6": the side with no am/pm follows the other, or the day order (open before close).
    open_ap = ap1 or (ap2 if ap2 and int(h1) <= int(h2) else None)
    start, end = _minutes(h1, mi1, open_ap), _minutes(h2, mi2, ap2)
    if start is None or end is None:
        return None
    if not ap2 and end <= start and end < 12 * 60:
        end += 12 * 60  # "10 to 6": closing is the evening
    return (start, end) if end > start else None


def _ends_sentence(rest: str) -> bool:
    """The matched "p.m." full stop ends the sentence: nothing follows, or a capital letter does."""
    rest = rest.lstrip()
    return not rest or rest[0].isupper()


def hours_issues(src: dict) -> list[dict]:
    """A day-time range in the Profile that is not one of the Open hours blocks. Only the Profile
    (the setting is the truth for hours) and only when the hours are set."""
    cfg = src.get("hours_cfg")
    if not cfg or not cfg.get("set"):
        return []
    from app.services import booking_setup as bsetup

    blocks = {b for day in bsetup.hours_minutes(cfg.get("hours")).values() for b in day}
    if not blocks:
        return []
    truth = open_hours.summary(cfg)
    out = []
    for line in _hours_sentences(src["description"]):
        about_hours = bool(_HOURS_WORD_RE.search(line))
        beside_available = bool(_AVAILABLE_RE.search(line))
        if not (about_hours or beside_available):
            continue  # "Yoga class 7am-8am" is not about opening times, however clear the time
        ranges = [(m, _range_minutes(m)) for m in _HOURS_RE.finditer(line)]
        # "Available for 2 to 3 guests" is not hours: "available" counts only beside an explicit time.
        ranges = [(m, r) for m, r in ranges if r and (about_hours or _explicit_time(m))]
        wrong = [m for m, r in ranges if r not in blocks]
        if not wrong:
            continue
        issue = _issue("hours", "description", None, None, True, line,
                       "Opening hours are different from your Open hours setting", f"Your Open hours setting: {truth}")
        # Write a replacement only when it is surely the opening times: one block, every flagged span
        # plainly a time ("9am-5pm", "9:30 to 7") and an opening word in the sentence (not just a day name,
        # "daily" or "every day": "Yoga every Monday 7am-8am"). Otherwise the client edits it.
        # A span glued to the next word ("5pmx", "5pmIST": not a meridiem, so the span ends at "5") would
        # read "6 PMpmx" once rewritten: keep the flag, propose nothing. Checked on the output too, so no
        # regex gap can ever put an inserted AM/PM against a letter.
        glued = any(line[m.end():m.end() + 1].isalnum() for m in wrong)
        if (len(blocks) == 1 and not glued and all(_explicit_time(m) for m in wrong)
                and _OPENING_WORD_RE.search(line)):
            start, end = next(iter(blocks))
            proposed = line
            for m in reversed(wrong):
                tail = "." if m.group().endswith(".") and _ends_sentence(line[m.end():]) else ""
                proposed = proposed[:m.start()] + f"{open_hours._clock(start)}–{open_hours._clock(end)}{tail}" + proposed[m.end():]
            if not _GLUED_MERIDIEM_RE.search(proposed):
                issue["proposed"] = proposed
        out.append(issue)
    return out


def deterministic_issues(src: dict) -> list[dict]:
    return (price_issues(src) + never_ask_issues(src) + handover_issues(src)
            + phone_issues(src) + hours_issues(src))


# ─── Model pass ───────────────────────────────────────────────────────────────

_SYSTEM = """You check a business's WhatsApp assistant setup for contradictions. It reads four places before every reply: the DESCRIPTION (its Profile), the KNOWLEDGE files, the SITUATIONS (WHEN a customer is in some situation, DO this), and the SERVICES PAGE.

Part 1, issues. The SERVICES PAGE is the truth: what is sold and paid for right in this chat, the prices, the details collected before payment, and that a person on the team replies in this chat when the assistant brings one in.

Find lines in the DESCRIPTION (including its section "WHAT ANRIL SAYS WHEN IT BRINGS IN YOUR TEAM", the wording Anril uses to bring a person in), the KNOWLEDGE files and the SITUATIONS that contradict it, for example: a different price, telling customers to buy or pay somewhere else for something sold in this chat, saying not to ask for a detail the Services page collects, sending customers elsewhere to reach a person. Report only real contradictions, not missing information. Signing up, registering, logging in or downloading an app is not buying, so a line about it is never a contradiction. Also report every FLAGGED line you are given.

For each, copy the contradicting line EXACTLY as written into "quote" (for a situation, the line from its DO), and write "proposed": that same line rewritten to agree with the Services page, keeping its language, tone and everything else it says; "" when the whole line should simply be removed. Never add a price, number or link that is not on the Services page or in the line itself.

Part 2, pairs. Also find two lines from two different places that contradict EACH OTHER, whichever one is right. Look only for: (a) a DESCRIPTION line against a KNOWLEDGE line (for example delivery in 3 days against 5 to 7 days); (b) a KNOWLEDGE line against a line in another KNOWLEDGE file (for example a refund in 7 days against 3 days); (c) a SITUATION's DO that breaks a never-rule in the DESCRIPTION (for example "never promise a refund" against a DO that promises one). Report only real contradictions of fact or rule, not different wording and not missing information. Do not pair a line with the SERVICES PAGE here; that goes in part 1. Copy each of the two lines EXACTLY as written. Do not propose a rewrite: the owner picks which line to keep.

In "where", write "description", "knowledge" or "situation". "document_name" is the file name, or the WHEN line of a situation, or null for the description.

Reply with only JSON:
{"issues": [{"where": "description" | "knowledge" | "situation", "document_name": "file name, WHEN line or null", "quote": "exact line", "topic": "short, plain words", "proposed": "rewritten line or \\"\\""}],
"pairs": [{"topic": "short, plain words", "a": {"where": "description" | "knowledge" | "situation", "document_name": "file name, WHEN line or null", "quote": "exact line"}, "b": {"where": "description" | "knowledge" | "situation", "document_name": "file name, WHEN line or null", "quote": "exact line"}}]}"""

_SITUATION_PROMPT_BUDGET = 12_000


def _user_prompt(src: dict, flagged: list[dict]) -> str:
    parts = [f"SERVICES PAGE:\n{services_summary(src) or '(nothing configured)'}"]
    parts.append(f"DESCRIPTION:\n{src['description'] or '(empty)'}")
    for doc in src["documents"]:
        parts.append(f"KNOWLEDGE <<{doc['name']}>>:\n{doc['text']}")
    budget, cards = _SITUATION_PROMPT_BUDGET, []
    for card in src.get("situations") or []:
        entry = f"<<{card['when']}>>\nWHEN: {card['when']}\nDO: {card['do']}"
        if len(entry) > budget:
            break
        budget -= len(entry)
        cards.append(entry)
    if cards:
        parts.append("SITUATIONS (WHEN -> DO):\n" + "\n\n".join(cards))
    if flagged:
        parts.append("FLAGGED (must be in your answer, with a proposed fix):\n" + "\n".join(
            f"- [{i['where']}{' ' + i['document_name'] if i['document_name'] else ''}] {i['quote']}" for i in flagged
        ))
    return "\n\n".join(parts)


def _known_text(src: dict) -> str:
    """What a proposed wording may quote numbers from: the Services page, the business phone and
    the open hours (each is a fact the client set up somewhere else)."""
    return "\n".join(part for part in (services_summary(src), src.get("phone") or "", src.get("hours") or "") if part)


def _candidates(src: dict, where: str, name: str | None):
    """(text, id, name) of each source a model answer may mean. Two files or two Situations can
    share a name, so every one is tried."""
    if where == "description":
        yield src["description"], None, None
    elif where == "knowledge":
        for doc in src["documents"]:
            if doc["name"] == name:
                yield doc["text"], doc["id"], doc["name"]
    elif where == "situation":
        for card in src.get("situations") or []:
            if card["when"] == name:
                yield card["do"], card["id"], card["when"]


def _line_in(text: str, quote: str) -> str | None:
    """The quote as it stands in the source: the sentence or line it copies, whitespace aside."""
    target = normalize(quote)
    if not target:
        return None
    for sentence in _sentences(text):
        if normalize(sentence) == target:
            return sentence
    for line in lines_of(text):
        if normalize(line) == target or target in normalize(line):
            return quote.strip() if quote.strip() in line else line.strip()
    return None


def _sold_stems(src: dict) -> set[str]:
    """The first 5 letters of each 4+ letter word in every product and package name, so
    "ask your question" names Detailed Question, and "reports" or "jathagathai" name
    Report or Jathagam. Split on spaces and punctuation, not \\w, which breaks Tamil script."""
    names = [item.get("name") or "" for item in src["catalog"]]
    if src["selling"]:
        from app.services import intake
        names += [leaf.get("name") or "" for leaf in deal_engine._leaves(intake.normalize_packages(src["config"]))]
    words = (w for name in names for w in re.split(r"[\s\-_,.;:/()&+]+", name.lower()))
    return {w[:5] for w in words if len(w) >= 4}


def only_about_signing_up(line: str, src: dict) -> bool:
    """True for "register on our website" and the like: a sign-up step that names nothing
    on the Services page and says nothing about buying, paying or reaching a person."""
    if not _SIGN_UP_RE.search(line) or _BUY_RE.search(line) or _CONTACT_RE.search(line):
        return False
    lowered = line.lower()
    return not any(stem in lowered for stem in _sold_stems(src))


def _is_flagged(line: str, flagged: list[dict]) -> bool:
    target = normalize(line)
    return any(normalize(f["quote"]) in target or target in normalize(f["quote"]) for f in flagged)


def validate_model_issues(items, src: dict, flagged: list[dict] | None = None) -> list[dict]:
    """Keep only issues whose quote really is in the named source and is not just a sign-up
    step, and drop a proposed fix that brings in a number or link found in neither the line
    nor what the client set up elsewhere (Services page, business phone, open hours). A FLAGGED
    line is always kept: the code already found it, and the model's answer is only its wording."""
    known = _known_text(src)
    out = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        where = str(item.get("where") or "").strip().lower()
        if where not in ("description", "knowledge", "situation"):
            continue
        name = item.get("document_name") if where != "description" else None
        found = _find_line(src, where, name, str(item.get("quote") or ""))
        if not found:
            continue
        line, doc_id, doc_name = found
        if only_about_signing_up(line, src) and not _is_flagged(line, flagged or []):
            continue
        proposed: str | None = str(item.get("proposed") or "").strip()
        if normalize(proposed) == normalize(line) or _unverified_tokens(proposed, line, known):
            proposed = None  # no real change, or it brings in a figure from nowhere
        issue = _issue(
            "other", where, doc_id, doc_name, True,
            line, str(item.get("topic") or "Disagrees with your Services page").strip()[:160],
            "What your Services page says wins",
        )
        issue["proposed"] = proposed
        out.append(issue)
    return out


def _find_line(src: dict, where: str, name: str | None, quote: str) -> tuple[str, str | None, str | None] | None:
    """(line as it stands, source id, source name) when the quote is really in the named source."""
    for text, doc_id, doc_name in _candidates(src, where, name):
        line = _line_in(text or "", quote)
        if line:
            return line, doc_id, doc_name
    return None


_PAIR_SIDES = (
    frozenset({"description", "knowledge"}),    # Profile vs file
    frozenset({"knowledge"}),                   # file vs file
    frozenset({"description", "situation"}),    # Situation vs a Profile never-rule
)


def _side(raw, src: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    where = str(raw.get("where") or "").strip().lower()
    if where not in ("description", "knowledge", "situation"):
        return None
    name = raw.get("document_name") if where != "description" else None
    found = _find_line(src, where, name, str(raw.get("quote") or ""))
    if not found:
        return None
    line, doc_id, doc_name = found
    return {"where": where, "document_id": doc_id, "document_name": doc_name, "quote": line[:_LINE_MAX]}


def validate_pairs(items, src: dict) -> list[dict]:
    """Pair issues (two lines that disagree with each other) from the model's "pairs". Kept only
    when both quotes really are in the sources they name, the two are different lines, and the
    two places are one of the three comparisons we ask for. The client picks the line to keep."""
    out = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        a, b = _side(item.get("a"), src), _side(item.get("b"), src)
        if not a or not b or frozenset({a["where"], b["where"]}) not in _PAIR_SIDES:
            continue
        if (a["where"], a["document_id"], normalize(a["quote"])) == (b["where"], b["document_id"], normalize(b["quote"])):
            continue
        out.append({
            "kind": "pair", "where": "pair", "pick": True, "a": a, "b": b, "document_id": None, "document_name": None,
            "editable": True, "topic": str(item.get("topic") or "These two lines disagree").strip()[:160],
            "truth": "Neither line is on your Services page: choose the one to keep", "proposed": None,
        })
    return out


def _enough_to_compare(src: dict) -> bool:
    """The model pass needs something to compare: the Services page against the other places, or at
    least two of the Profile, a file and a Situation against each other."""
    if src["selling"] or src["catalog"]:
        return True
    texts = bool(src["description"]) + len(src["documents"]) + bool(src.get("situations"))
    return texts >= 2


async def _model_issues(src: dict, flagged: list[dict], tenant_id: str) -> tuple[list[dict], bool]:
    """(issues and pairs, ran). ran is False when the model could not be reached: the code findings
    still stand, and the missing wording is written on the next check (see current_report). One
    model call covers both the Services page check and the comparisons."""
    if not _enough_to_compare(src):
        return [], True
    try:
        data = await llm_json(_SYSTEM, _user_prompt(src, flagged), tenant_id=tenant_id, max_tokens=3_500)
    except knowledge_docs.KnowledgeError as e:
        logger.warning("consistency: model pass skipped for tenant %s: %s", tenant_id, e)
        return [], False
    except Exception:
        logger.exception("consistency: model pass failed for tenant %s", tenant_id)
        return [], False
    data = data if isinstance(data, dict) else {}
    issues = validate_model_issues(data.get("issues"), src, flagged)
    if not (src["selling"] or src["catalog"]):
        # No Services page to contradict: a model "issue" here is a guess. Keep only the lines the code
        # already flagged (phone, hours), which the model is there to reword.
        issues = [i for i in issues if _is_flagged(i["quote"], flagged)]
    return issues + validate_pairs(data.get("pairs"), src), True


# ─── Description sections ─────────────────────────────────────────────────────

def section_of(description: str, quote: str) -> tuple[str | None, str | None]:
    """(key, label) of the parsed Description section that holds the quoted sentence.
    (None, None) when it sits in the free-text "other" area or cannot be found."""
    target = normalize(quote)
    if not target:
        return None, None
    parsed = business_profile.parse(description)
    for section in business_profile.SECTIONS:
        if target in normalize(parsed.sections.get(section.key)):
            return section.key, section.label
    return None, None


def with_sections(issues: list[dict], description: str) -> list[dict]:
    """Copies of the issues with section and section_label set. Only a Description issue
    can have a section; a knowledge file issue gets nulls so every issue has the same shape."""
    out = []
    for issue in issues:
        key, label = section_of(description, issue["quote"]) if issue.get("where") == "description" else (None, None)
        out.append({**issue, "section": key, "section_label": label})
    return out


def _fill_missing_sections(issues: list[dict], description: str) -> list[dict]:
    """A report saved before the section field existed: compute it on read (no model call)."""
    if all("section" in issue for issue in issues):
        return issues
    return [issue if "section" in issue else with_sections([issue], description)[0] for issue in issues]


# ─── Report ───────────────────────────────────────────────────────────────────

def _side_key(side: dict) -> str:
    return f"{side['where']}|{side.get('document_id') or ''}|{normalize(side['quote'])}"


def issue_key(issue: dict) -> str:
    if issue.get("pick"):  # a pair: the same two lines are the same issue whichever is called a
        raw = "pair|" + "||".join(sorted((_side_key(issue["a"]), _side_key(issue["b"]))))
    else:
        raw = f"{issue['where']}|{issue.get('document_id') or ''}|{normalize(issue['quote'])}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _narrower_keys(wide: dict, by_key: dict[str, dict]) -> list[str]:
    """Keys of the findings from the same source whose quote sits inside this wider quote: the
    scanner flags one sentence ("...₹49."), the model quotes the whole line ("...₹49. 😊")."""
    target = normalize(wide["quote"])
    return [
        key for key, other in by_key.items()
        if other["where"] == wide["where"] and other.get("document_id") == wide.get("document_id")
        and normalize(other["quote"]) != target and normalize(other["quote"]) in target
    ]


def merge(deterministic: list[dict], model: list[dict]) -> list[dict]:
    """One issue per source line. A deterministic finding keeps its precise topic and takes
    the model's proposed rewrite of the same line. When the model quotes a wider span than the
    scanner did, the model's card replaces the scanner's, keeping the scanner's topic."""
    by_key: dict[str, dict] = {}
    for issue in deterministic:
        by_key.setdefault(issue_key(issue), dict(issue))
    for issue in model:
        key = issue_key(issue)
        if issue.get("pick"):
            by_key.setdefault(key, dict(issue))
            continue
        if key in by_key:
            # A phone line is flag-only: the model's rewrite is never attached to it.
            if (by_key[key].get("kind") != "phone" and by_key[key].get("proposed") is None
                    and issue.get("proposed") is not None):
                by_key[key]["proposed"] = issue["proposed"]
            continue
        narrower = [by_key.pop(k) for k in _narrower_keys(issue, by_key)]
        if narrower:
            first = narrower[0]
            by_key[key] = {**issue, "kind": first["kind"], "topic": first["topic"], "truth": first["truth"]}
        else:
            by_key[key] = dict(issue)
    return [{**issue, "id": key} for key, issue in by_key.items()]


def _needs_wording(issue: dict) -> bool:
    """An issue the client can fix with Anril's wording. A pair has none (the client picks a line) and an
    hours issue may have none (the client edits the hours: Anril writes a replacement only when sure). A phone
    issue never has one: it is flag-only."""
    return issue.get("editable", True) and not issue.get("pick") and issue.get("kind") not in ("hours", "phone")


def load_report(tenant_id: str) -> dict:
    raw = get_setting(REPORT_KEY, tenant_id=tenant_id)
    try:
        data = json.loads(raw) if raw else {}
    except (ValueError, TypeError):
        data = {}
    return data if isinstance(data, dict) else {}


def _save_report(tenant_id: str, report: dict) -> None:
    save_setting(REPORT_KEY, json.dumps(report, ensure_ascii=False), tenant_id=tenant_id)
    invalidate_cache(REPORT_KEY)


def visible(report: dict) -> dict:
    dismissed = set(report.get("dismissed") or [])
    issues = [i for i in report.get("issues") or [] if i["id"] not in dismissed]
    return {**report, "issues": issues}


def _kept_dismissed(previous: dict, issues: list[dict], src: dict) -> list[dict]:
    """The dismissed issues this run did not find again (the model can leave one out, or fail). A
    dismissal lasts until the client restores it or the text that held the quote is gone: the stored
    issue is carried over, still hidden, while every quote in it is still in its source. If the text
    changed, the dismissal is dropped, so a later real problem is not hidden by an old one."""
    dismissed = set(previous.get("dismissed") or [])
    have = {i["id"] for i in issues}
    kept = []
    for old in previous.get("issues") or []:
        if not isinstance(old, dict) or old.get("id") not in dismissed or old["id"] in have:
            continue
        sides = [old.get("a"), old.get("b")] if old.get("pick") else [old]
        if all(isinstance(s, dict) and _find_line(src, s.get("where") or "", s.get("document_name"), s.get("quote") or "") for s in sides):
            kept.append(old)
    return kept


async def run_check(db, tenant_id: str) -> dict:
    """Recompute and store the report. Never raises for a model failure: the deterministic
    findings are still reported."""
    src = gather(db, tenant_id)
    found = deterministic_issues(src)
    model, ran = await _model_issues(src, found, tenant_id)
    issues = with_sections(merge(found, model), src["description"])
    previous = load_report(tenant_id)
    issues += _kept_dismissed(previous, issues, src)
    dismissed_ids = set(previous.get("dismissed") or [])
    report = {
        "issues": issues,
        # Every finding should come with Anril's wording. If the model was unreachable or skipped
        # one, the next page open checks again instead of leaving the client to type the fix.
        "suggestions_complete": ran and all(
            i.get("proposed") is not None for i in issues if _needs_wording(i) and i["id"] not in dismissed_ids
        ),
        "dismissed": [k for k in previous.get("dismissed") or [] if any(i["id"] == k for i in issues)],
        "fingerprint": fingerprint(src),
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_report(tenant_id, report)
    return {**visible(report), "dismissed_issues": dismissed_issues(report)}


async def run_check_safely(tenant_id: str) -> None:
    """Background entry point after a save: a failed check must never fail the save."""
    from app.db.supabase import get_supabase

    try:
        await run_check(get_supabase(), tenant_id)
    except Exception:
        logger.exception("consistency: background check failed for tenant %s", tenant_id)


def dismissed_issues(report: dict) -> list[dict]:
    """The hidden issues, in the short shape the "Dismissed (N)" list needs."""
    dismissed = set(report.get("dismissed") or [])
    return [
        {"id": i["id"], "topic": i.get("topic"), "quote": i.get("quote"), "where": i.get("where"),
         "document_name": i.get("document_name"), "section": i.get("section"),
         "section_label": i.get("section_label"), **({"a": i.get("a"), "b": i.get("b")} if i.get("pick") else {})}
        for i in report.get("issues") or [] if i["id"] in dismissed
    ]


def current_report(db, tenant_id: str) -> dict:
    raw = load_report(tenant_id)
    report = visible(raw)
    if not report.get("fingerprint"):
        return {"issues": [], "checked_at": None, "stale": True, "dismissed_issues": []}
    complete = report.get("suggestions_complete")
    if complete is None:  # a report saved before this flag existed
        complete = all(i.get("proposed") is not None for i in report["issues"] if _needs_wording(i))
    src = gather(db, tenant_id)
    stale = report["fingerprint"] != fingerprint(src) or not complete
    description = src.get("description") or ""
    hidden = dismissed_issues({**raw, "issues": _fill_missing_sections(raw.get("issues") or [], description)})
    return {
        "issues": _fill_missing_sections(report["issues"], description), "checked_at": report.get("checked_at"),
        "stale": stale, "suggestions_complete": complete, "dismissed_issues": hidden,
    }


def dismiss(tenant_id: str, issue_id: str) -> None:
    report = load_report(tenant_id)
    dismissed = list(dict.fromkeys([*(report.get("dismissed") or []), issue_id]))
    _save_report(tenant_id, {**report, "dismissed": dismissed})


class FixError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _replace_line(text: str, quote: str, proposed: str) -> str:
    """Replace the quoted sentence (or whole line) where it stands; an empty proposal removes it."""
    quote = quote.strip()
    lines = text.split("\n")
    for i, current in enumerate(lines):
        if quote and quote in current:
            replaced = current.replace(quote, proposed, 1)
            indent = replaced[: len(replaced) - len(replaced.lstrip())]
            body = re.sub(r"[ \t]{2,}", " ", replaced.strip())
            if body:
                lines[i] = indent + body
            else:
                lines.pop(i)
            return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
        if normalize(current) == normalize(quote):
            if proposed:
                lines[i] = current.replace(current.strip(), proposed)
            else:
                lines.pop(i)
            return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    raise FixError("That text has changed since Anril checked. Check again to see the latest.", 409)


OWNER_ONLY_MESSAGE = "Only an owner can change the Profile"
PICK_MESSAGE = "Choose which line to keep."
SITUATION_GONE_MESSAGE = "That Situation is gone. Check again."


def _situation_row(db, tenant_id: str, card_id) -> dict:
    """This business's Situation, or FixError(404). Another business's card is never found."""
    from app.services import ai_teach, situations

    try:
        return situations.get_card_row(db, tenant_id, str(card_id or ""))
    except (ai_teach.TeachError, ai_teach.TableMissing) as e:
        raise FixError(SITUATION_GONE_MESSAGE, 404) from e


def _save_situation_do(db, tenant_id: str, card_id: str, do: str, user_id: str | None) -> None:
    """Change one Situation's DO line the way the Situations page does: a version is saved and the
    WHEN (so its stored meaning) is left alone."""
    from app.services import ai_teach, situations

    try:
        situations.edit_card(db, tenant_id, card_id, None, do, user_id=user_id)
    except (ai_teach.TeachError, ai_teach.TableMissing) as e:
        raise FixError(str(e) or "Could not save the change.", getattr(e, "status", 400)) from e


def _profile_cap_error(current: str, new_text: str) -> str | None:
    """Why a Profile fix may not be saved, or None. The Profile is capped at HARD_WORD_LIMIT words; a fix
    that does not make an over-cap Profile longer still goes through (it never makes things worse)."""
    words = business_profile.word_count(new_text)
    if words <= business_profile.HARD_WORD_LIMIT or words <= business_profile.word_count(current):
        return None
    return (f"This change would make your Profile {words:,} words; the most is "
            f"{business_profile.HARD_WORD_LIMIT:,}. Shorten the Profile first, then fix this.")


def _write_line(db, tenant_id: str, target: dict, proposed: str, *, user_id: str | None, is_owner: bool) -> dict:
    """Replace target's quoted line with proposed, in the Profile, a Situation or a file, and say
    what was written. The Profile is owner-only."""
    from app.services import knowledge_versions as kv

    if target["where"] == "description":
        if not is_owner:
            raise FixError(OWNER_ONLY_MESSAGE, 403)
        current = kv.current_description(tenant_id)
        new_text = _replace_line(current, target["quote"], proposed)
        too_long = _profile_cap_error(current, new_text)
        if too_long:
            raise FixError(too_long, 422)
        kv.save_description(db, tenant_id, new_text, "edit", user_id)  # knowledge_versions_reason_check allows only its fixed reasons
        return {"where": "description", "description": new_text}
    if target["where"] == "situation":
        row = _situation_row(db, tenant_id, target.get("document_id"))
        _save_situation_do(db, tenant_id, row["id"], _replace_line(str(row.get("reply") or "").strip(), target["quote"], proposed), user_id)
        return {"where": "situation", "item_id": row["id"]}
    doc = next((d for d in _documents(db, tenant_id) if d["id"] == target.get("document_id")), None)
    if not doc:
        raise FixError("That file is gone. Check again.", 404)
    facts = knowledge_docs.update_facts(db, tenant_id, doc["id"], _replace_line(doc["text"], target["quote"], proposed), user_id)
    return {"where": "knowledge", "document_id": doc["id"], **facts}


def apply_fix(
    db, tenant_id: str, issue_id: str, *, user_id: str | None, is_owner: bool, text: str | None = None,
    keep: Literal["a", "b"] | None = None,
) -> dict:
    """Apply the proposed (or the client's own edited) wording for one issue. The Services
    page is never changed here; the other source is.

    A pair issue (pick) has no winner: keep says which of its two lines stays, and the other line
    is rewritten to match it. Only the Profile is owner-only; a file or a Situation is not."""
    report = load_report(tenant_id)
    issue = next((i for i in report.get("issues") or [] if i["id"] == issue_id), None)
    if not issue:
        raise FixError("Anril no longer sees this problem. Check again.", 404)
    if issue.get("pick"):
        if keep not in ("a", "b"):
            raise FixError(PICK_MESSAGE, 400)
        kept, other = (issue["a"], issue["b"]) if keep == "a" else (issue["b"], issue["a"])
        if not _find_line(gather(db, tenant_id), kept["where"], kept.get("document_name"), kept["quote"]):
            raise FixError("That text has changed since Anril checked. Check again to see the latest.", 409)
        # The kept line is the client's own text, so the new-number check does not apply to it.
        result = {**_write_line(db, tenant_id, other, kept["quote"], user_id=user_id, is_owner=is_owner), "pick": True}
    else:
        proposed = (text if text is not None else issue.get("proposed"))
        if proposed is None:
            raise FixError("There is no suggested wording for this one. Type your own, or edit the source.")
        proposed = proposed.strip()
        if proposed and _unverified_tokens(proposed, issue["quote"], _known_text(gather(db, tenant_id))):
            raise FixError("The new wording has a price, number or link that isn't on your Services page.")
        result = _write_line(db, tenant_id, issue, proposed, user_id=user_id, is_owner=is_owner)
    remaining = [i for i in report.get("issues") or [] if i["id"] != issue_id]
    _save_report(tenant_id, {**report, "issues": remaining})
    return {"applied": issue_id, **result}


# ─── Bulk actions ─────────────────────────────────────────────────────────────
# One request, in order: the report is read, changed and saved whole, so two parallel calls
# would overwrite each other. The per-item checks mirror apply_fix (kept inline there, so they
# are repeated here; test_consistency_bulk.py's parity test guards drift).

STALE_MESSAGE = "Issues changed, reload"


class _Outcome(Exception):
    """One issue that a batch fix did not apply. kind is "skipped" (not tried) or "failed"."""

    def __init__(self, kind: str, code: str, reason: str):
        super().__init__(reason)
        self.kind, self.code, self.reason = kind, code, reason


def _entry(issue_id: str, code: str, reason: str) -> dict:
    return {"id": issue_id, "reason": reason, "code": code}


def _load_matching_report(tenant_id: str, checked_at: str) -> dict:
    report = load_report(tenant_id)
    if report.get("checked_at") != checked_at:
        raise FixError(STALE_MESSAGE, 409)
    return report


class _FixBatch:
    """The in-memory state of one batch fix: Description and file texts chained edit by edit,
    and which issue ids each pending save covers."""

    def __init__(self, db, tenant_id: str, is_owner: bool):
        self.db, self.tenant_id, self.is_owner = db, tenant_id, is_owner
        self.description: str | None = None
        self.description_ids: list[str] = []
        self.file_texts: dict[str, str] = {}
        self.file_ids: dict[str, list[str]] = {}
        self.situation_texts: dict[str, str] = {}
        self.situation_ids: dict[str, list[str]] = {}
        self._truth: str | None = None
        self._docs: dict[str, dict] | None = None

    def truth(self) -> str:
        if self._truth is None:
            self._truth = _known_text(gather(self.db, self.tenant_id))
        return self._truth

    def docs(self) -> dict[str, dict]:
        if self._docs is None:
            self._docs = {d["id"]: d for d in _documents(self.db, self.tenant_id)}
        return self._docs

    def plan(self, issue: dict) -> None:
        """Chain this issue's edit in memory, or raise _Outcome saying why not."""
        if issue.get("pick"):  # two lines disagree and nobody has said which to keep: never guess
            raise _Outcome("skipped", "needs_choice", PICK_MESSAGE)
        proposed = issue.get("proposed")
        if proposed is None:
            raise _Outcome("skipped", "no_proposal",
                           "There is no suggested wording for this one. Type your own, or edit the source.")
        proposed = proposed.strip()
        if proposed and _unverified_tokens(proposed, issue["quote"], self.truth()):
            raise _Outcome("failed", "unverified_tokens",
                           "The new wording has a price, number or link that isn't on your Services page.")
        if issue["where"] == "description":
            self._plan_description(issue, proposed)
        elif issue["where"] == "situation":
            self._plan_situation(issue, proposed)
        else:
            self._plan_file(issue, proposed)

    def _plan_description(self, issue: dict, proposed: str) -> None:
        from app.services import knowledge_versions as kv

        if not self.is_owner:
            raise _Outcome("skipped", "owner_only", OWNER_ONLY_MESSAGE)
        current = self.description if self.description is not None else kv.current_description(self.tenant_id)
        new_text = _chained_replace(current, issue["quote"], proposed)
        too_long = _profile_cap_error(current, new_text)
        if too_long:
            raise _Outcome("skipped", "too_long", too_long)
        self.description = new_text
        self.description_ids.append(issue["id"])

    def _plan_file(self, issue: dict, proposed: str) -> None:
        doc = self.docs().get(issue.get("document_id"))
        if not doc:
            raise _Outcome("failed", "file_gone", "That file is gone. Check again.")
        current = self.file_texts.get(doc["id"], doc["text"])
        self.file_texts[doc["id"]] = _chained_replace(current, issue["quote"], proposed)
        self.file_ids.setdefault(doc["id"], []).append(issue["id"])

    def _plan_situation(self, issue: dict, proposed: str) -> None:
        card_id = str(issue.get("document_id") or "")
        if card_id not in self.situation_texts:
            try:
                row = _situation_row(self.db, self.tenant_id, card_id)
            except FixError as e:
                raise _Outcome("failed", "situation_gone", str(e)) from e
            self.situation_texts[card_id] = str(row.get("reply") or "").strip()
        self.situation_texts[card_id] = _chained_replace(self.situation_texts[card_id], issue["quote"], proposed)
        self.situation_ids.setdefault(card_id, []).append(issue["id"])

    def commit(self, user_id: str | None) -> tuple[list[dict], list[dict]]:
        """Save once per target. Returns (index jobs for the files written, failed entries
        for the issues whose save did not go through)."""
        from app.services import knowledge_versions as kv

        jobs: list[dict] = []
        failed: list[dict] = []
        if self.description_ids:
            error = _try_save(lambda: kv.save_description(self.db, self.tenant_id, self.description, "edit", user_id))
            failed += [_entry(i, "save_failed", error) for i in self.description_ids if error]
        for doc_id, text in self.file_texts.items():
            holder: dict = {}
            error = _try_save(lambda: holder.update(knowledge_docs.update_facts(self.db, self.tenant_id, doc_id, text, user_id)))
            if error:
                failed += [_entry(i, "save_failed", error) for i in self.file_ids[doc_id]]
            else:
                jobs.append({"document_id": doc_id, "facts": holder["facts"],
                             "campaign_tag_id": holder.get("campaign_tag_id")})
        for card_id, do in self.situation_texts.items():
            error = _try_save(lambda: _save_situation_do(self.db, self.tenant_id, card_id, do, user_id))
            failed += [_entry(i, "save_failed", error) for i in self.situation_ids[card_id] if error]
        return jobs, failed


def _chained_replace(text: str, quote: str, proposed: str) -> str:
    try:
        return _replace_line(text, quote, proposed)
    except FixError as e:
        raise _Outcome("failed", "text_changed", str(e)) from e


def _try_save(write) -> str | None:
    """Run one save; the error message to show, or None when it went through."""
    try:
        write()
    except Exception as e:  # a failed save must be reported per issue, never swallowed
        logger.exception("consistency: batch save failed")
        return str(e) or "Could not save the change."
    return None


def apply_fixes(db, tenant_id: str, issue_ids: list[str], checked_at: str, *, user_id: str | None, is_owner: bool) -> dict:
    """Fix many issues with their proposed wording, in order, in one request. Description and
    file edits are chained in memory and saved once per target; the report is saved once.
    Raises FixError(409) when checked_at is not the stored report's.

    Returns {applied, skipped, failed, index_jobs, recheck}: the first three are the response;
    index_jobs (one per file written) and recheck are for the route's background work."""
    report = _load_matching_report(tenant_id, checked_at)
    issues = {i["id"]: i for i in report.get("issues") or []}
    batch = _FixBatch(db, tenant_id, is_owner)
    planned: list[str] = []
    skipped: list[dict] = []
    failed: list[dict] = []
    for issue_id in dict.fromkeys(issue_ids):
        issue = issues.get(issue_id)
        if not issue:
            failed.append(_entry(issue_id, "not_found", "Anril no longer sees this problem. Check again."))
            continue
        try:
            batch.plan(issue)
        except _Outcome as o:
            (skipped if o.kind == "skipped" else failed).append(_entry(issue_id, o.code, o.reason))
        else:
            planned.append(issue_id)
    index_jobs, save_failed = batch.commit(user_id) if planned else ([], [])
    failed += save_failed
    lost = {f["id"] for f in save_failed}
    applied = [i for i in planned if i not in lost]
    if applied:
        remaining = [i for i in report.get("issues") or [] if i["id"] not in set(applied)]
        _save_report(tenant_id, {**report, "issues": remaining})
    return {"applied": applied, "skipped": skipped, "failed": failed, "index_jobs": index_jobs,
            "recheck": bool(applied)}


def dismiss_many(tenant_id: str, issue_ids: list[str], checked_at: str) -> dict:
    """Hide many issues at once. An id the report does not hold is reported, not stored."""
    report = _load_matching_report(tenant_id, checked_at)
    known = {i["id"] for i in report.get("issues") or []}
    wanted = list(dict.fromkeys(issue_ids))
    done = [i for i in wanted if i in known]
    skipped = [_entry(i, "not_found", "Anril no longer sees this problem.") for i in wanted if i not in known]
    if done:
        dismissed = list(dict.fromkeys([*(report.get("dismissed") or []), *done]))
        _save_report(tenant_id, {**report, "dismissed": dismissed})
    return {"dismissed": done, "skipped": skipped}


def restore(tenant_id: str, issue_ids: list[str]) -> dict:
    """Bring dismissed issues back. They were only hidden, so the report still holds them."""
    report = load_report(tenant_id)
    dismissed = list(report.get("dismissed") or [])
    wanted = list(dict.fromkeys(issue_ids))
    done = [i for i in wanted if i in dismissed]
    skipped = [_entry(i, "not_dismissed", "This one is not dismissed.") for i in wanted if i not in dismissed]
    if done:
        _save_report(tenant_id, {**report, "dismissed": [i for i in dismissed if i not in set(done)]})
    return {"restored": done, "skipped": skipped}
