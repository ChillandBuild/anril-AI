"""Purpose-based privacy guard for Mem0 / Release B memory writing.

Separates what data is allowed per purpose:
- ``reply``: live reply generation keeps authorised app functionality working
  (for example astrology or callback/booking context).
- ``chat_history``: saved ``companion_messages`` preserve existing
  ``memory_card.mask_secrets`` behaviour unchanged.
- ``memory_writer``: strict scrubbing before anything reaches the Mem0 writer queue,
  buffer, or provider dispatch (no phone numbers, OTPs/PINs, secrets/API keys/cards,
  emails, or sensitive birth details such as DOB, birth time, birth place, coordinates).
- ``logs``: strict metadata only — redaction kind tags via ``safe_log_summary``,
  never raw PII, secrets, or conversational text.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType

from app.companion import birth_guard, memory_card

# Explicit purpose-based data permission matrix (read-only mapping).
PURPOSE_PERMISSIONS: MappingProxyType[str, MappingProxyType[str, str]] = MappingProxyType(
    {
        "reply": MappingProxyType(
            {
                "description": "Live reply generation; keeps authorised app functionality working.",
                "phone_numbers": "allow",
                "emails": "allow",
                "birth_details": "allow_unless_chart_guard",
                "otps_and_pins": "allow_in_turn_only",
                "secrets_and_keys": "deny",
                "life_facts": "allow",
            }
        ),
        "chat_history": MappingProxyType(
            {
                "description": "Saved companion_messages via memory_card.mask_secrets (unchanged).",
                "phone_numbers": "allow",
                "emails": "allow",
                "birth_details": "allow",
                "otps_and_pins": "redact",
                "secrets_and_keys": "redact",
                "life_facts": "allow",
            }
        ),
        "memory_writer": MappingProxyType(
            {
                "description": (
                    "Strict Mem0 writer queue: NO phone numbers, OTPs/PINs, secrets/API keys, "
                    "emails, or sensitive birth details (DOB, birth time, birth place, coordinates)."
                ),
                "phone_numbers": "redact",
                "emails": "redact",
                "birth_details": "redact",
                "otps_and_pins": "redact",
                "secrets_and_keys": "redact",
                "life_facts": "allow",
            }
        ),
        "logs": MappingProxyType(
            {
                "description": "Strict diagnostics/logs: redacted kind tags only, never raw PII or text.",
                "phone_numbers": "deny",
                "emails": "deny",
                "birth_details": "deny",
                "otps_and_pins": "deny",
                "secrets_and_keys": "deny",
                "life_facts": "deny",
                "redacted_kinds_summary": "allow",
            }
        ),
    }
)

PHONE_HIDDEN = "[phone hidden]"
EMAIL_HIDDEN = "[email hidden]"

# --- Secret / API key patterns not covered by memory_card.mask_secrets -----------------

_API_TOKEN_RE = re.compile(
    r"(?<!\w)(?:"
    r"sk-[A-Za-z0-9_-]{6,}"
    r"|AIza[A-Za-z0-9_-]{8,}"
    r"|gh[pousr]_[A-Za-z0-9_]{10,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{12,}"
    r"|Bearer[ \t]+[A-Za-z0-9._=-]+(?<![.])"
    r")",
    re.IGNORECASE,
)

_KV_SECRET_RE = re.compile(
    r"\b(api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key|client[_-]?secret)"
    r"([ \t]*(?:is|:|=)[ \t]*)(\S+)",
    re.IGNORECASE,
)

_OTP_DETECT_RE = re.compile(
    r"\b(?:otp|passcode|mpin|tpin|(?:atm|upi)?[ \t]*pin(?![ \t]*code)|"
    r"verification[ \t]*code|verify[ \t]*code|security[ \t]*code|login[ \t]*code|"
    r"auth(?:entication)?[ \t]*code|2fa[ \t]*code|mfa[ \t]*code|confirmation[ \t]*code|"
    r"reset[ \t]*code)\b|ஓடிபி|பாஸ்கோட்|பின்",
    re.IGNORECASE,
)

_NON_OTP_SECRET_DETECT_RE = re.compile(
    r"\b(?:password|pass[ \t]*word|cvv|aadha+r|pan(?:[ \t]*(?:card|number|no))?|ifsc|ssn|"
    r"(?:account|a/c|card|passport)[ \t]*(?:number|no)?)\b|"
    r"\b[A-Za-z]{5}\d{4}[A-Za-z]\b|\b[A-Za-z]{4}0[A-Za-z0-9]{6}\b|"
    r"\d(?:[\s.-]?\d){11,}",
    re.IGNORECASE,
)

# --- Extra OTP / verification code / PIN cues (English, Tanglish, Tamil) ---------------

_OTP_CUE = (
    r"(?:otp|one[- \t]*time[- \t]*(?:pass(?:word|code)|code)|"
    r"verification[ \t]*code|verify[ \t]*code|security[ \t]*code|login[ \t]*code|"
    r"auth(?:entication)?[ \t]*code|2fa[ \t]*code|mfa[ \t]*code|confirmation[ \t]*code|"
    r"reset[ \t]*code|secret[ \t]*code|passcode|mpin|tpin|"
    r"(?:atm[ \t]*|upi[ \t]*)?pin(?![ \t]*code))"
)

_OTP_CODE_DIGITS = r"\d(?:[ \t-]?\d){3,7}"

_OTP_KEY_THEN_DIGITS_RE = re.compile(
    rf"(\b{_OTP_CUE}\b[^.\n,;?\d]{{0,30}}?)({_OTP_CODE_DIGITS})(?!\d)",
    re.IGNORECASE,
)

_TAMIL_OTP_KEY_THEN_DIGITS_RE = re.compile(
    rf"((?:ஓடிபி|பாஸ்கோட்|பின்)[^.\n,;?\d]{{0,24}}?)({_OTP_CODE_DIGITS})(?!\d)",
)

_BARE_CODE_THEN_DIGITS_RE = re.compile(
    r"(?<!pin[ \t])(?<!postal[ \t])(?<!zip[ \t])(?<!area[ \t])(?<!country[ \t])"
    r"(?<!std[ \t])(?<!isd[ \t])(?<!dial[ \t])(?<!promo[ \t])(?<!coupon[ \t])"
    r"(?<!discount[ \t])(?<!offer[ \t])(?<!referral[ \t])(?<!voucher[ \t])"
    r"(?<!error[ \t])(?<!status[ \t])(?<!http[ \t])(?<!branch[ \t])(?<!bank[ \t])"
    r"(?<!swift[ \t])(?<!micr[ \t])(?<!ifsc[ \t])(?<!hs[ \t])(?<!hsn[ \t])(?<!sac[ \t])"
    r"(?<!course[ \t])(?<!subject[ \t])(?<!room[ \t])(?<!order[ \t])(?<!product[ \t])"
    r"(?<!item[ \t])(?<!dress[ \t])(?<!color[ \t])"
    rf"(\bcode\b[ \t]*(?:is|:|=|-)[ \t]*)({_OTP_CODE_DIGITS})(?!\d)",
    re.IGNORECASE,
)

_DIGITS_THEN_OTP_KEY_RE = re.compile(
    rf"(?<!\d)({_OTP_CODE_DIGITS})([^.\n,;?\d]{{1,30}}?(?:\b{_OTP_CUE}\b|ஓடிபி|பாஸ்கோட்|பின்))",
    re.IGNORECASE,
)

_DIGITS_THEN_THE_CODE_RE = re.compile(
    rf"(?<!\d)({_OTP_CODE_DIGITS})([ \t]+(?:is[ \t]+(?:my|the)|dhaan|than)[ \t]+code\b)",
    re.IGNORECASE,
)

# --- Email & Phone patterns -------------------------------------------------------------

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

_PHONE_RE = re.compile(
    r"(?:"
    # International +<cc> ... (compact or grouped across horizontal whitespace/hyphen/dot)
    r"(?<!\w)\+\d{1,3}(?:[ \t.-]?\(\d{1,4}\))?(?:[ \t.-]?\d{2,10}){1,4}(?!\d)"
    # 91-prefixed 12-digit Indian mobile without '+'
    r"|(?<!\d)91[ \t.-]?[6-9]\d{4}[ \t.-]?\d{5}(?!\d)"
    r"|(?<!\d)91[ \t.-]?[6-9]\d{2}[ \t.-]?\d{3}[ \t.-]?\d{4}(?!\d)"
    # 0-prefixed 11-digit Indian mobile
    r"|(?<!\d)0[6-9]\d{4}[ \t.-]?\d{5}(?!\d)"
    r"|(?<!\d)0[6-9]\d{2}[ \t.-]?\d{3}[ \t.-]?\d{4}(?!\d)"
    # 0-prefixed Indian STD landline (separator required so dates never match)
    r"|(?<!\d)0\d{2,4}[ \t.-]\d{3,4}[ \t.-]?\d{3,4}(?!\d)"
    # Parenthesised area code (10-11 digits)
    r"|(?<!\d)\(0?\d{2,4}\)[ \t.-]?\d{3,4}[ \t.-]?\d{3,4}(?!\d)"
    # 10-digit Indian mobile
    r"|(?<!\d)[6-9]\d{9}(?!\d)"
    r"|(?<!\d)[6-9]\d{4}[ \t.-]\d{5}(?!\d)"
    r"|(?<!\d)[6-9]\d{2}[ \t.-]\d{3}[ \t.-]\d{4}(?!\d)"
    r"|(?<!\d)[6-9]\d{3}[ \t.-]\d{3}[ \t.-]\d{3}(?!\d)"
    # US/global 3-3-4 grouped 10-digit number
    r"|(?<!\d)[2-9]\d{2}[ \t.-]\d{3}[ \t.-]\d{4}(?!\d)"
    r")"
)

_CURRENCY_PREFIX_RE = re.compile(r"(?:₹|\$|rs\.?|inr)[ \t]*$", re.IGNORECASE)

# --- Supplemental birth-detail guards (beyond birth_guard.strip_birth_text) -------------

_MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"

_INLINE_BIRTH_FIELD_RE = re.compile(
    r"(?:"
    r"\b(?:tob|t\.o\.b\.?|time[ \t]+of[ \t]+birth)[ \t]*(?:is|:|=|-)[ \t]*"
    r"\d{1,2}(?:[:.]\d{2})?(?:[ \t]*(?:am|pm|a\.m\.|p\.m\.))?"
    r"|\b(?:pob|p\.o\.b\.?|place[ \t]+of[ \t]+birth)[ \t]*(?:is|:|=|-)[ \t]*"
    r"[A-Za-z][A-Za-z .'-]{1,40}(?=[,.;\n]|$)"
    r"|\b(?:lat(?:itude)?[ \t]*/[ \t]*long(?:itude)?|lat(?:itude)?|lon(?:gitude)?|"
    r"coordinates?|coords?)[ \t]*(?:is|:|=|-)?[ \t]*"
    r"-?\d{1,3}\.\d{2,}(?:[ \t]*[,/][ \t]*(?:lon(?:gitude)?[ \t]*(?:is|:|=)?[ \t]*)?-?\d{1,3}\.\d{2,})?"
    r")",
    re.IGNORECASE,
)

_BDAY_WORD_RE = re.compile(r"\b(?:birthday|b['’]?day)\b", re.IGNORECASE)
_BDAY_DATE_RE = re.compile(
    rf"\b\d{{1,2}}[-/.]\d{{1,2}}(?:[-/.]\d{{2,4}})?\b|"
    rf"\b\d{{4}}-\d{{1,2}}-\d{{1,2}}\b|"
    rf"\b\d{{1,2}}(?:st|nd|rd|th)?[ \t]+{_MONTHS}\b|"
    rf"\b{_MONTHS}[ \t]+\d{{1,2}}(?:st|nd|rd|th)?\b|"
    rf"(?<!\d)(?:19|20)\d{{2}}(?!\d)",
    re.IGNORECASE,
)

_LOWERCASE_BIRTH_PLACE_RE = re.compile(
    r"\b(?:born|birth)\b[^.\n,;?\d]{0,30}\b(?:in|at)[ \t]+"
    r"(?!the\b|a\b|an\b|my\b|our\b|hospital\b|home\b|india\b|town\b|city\b|village\b|"
    r"night\b|morning\b|afternoon\b|evening\b|noon\b|midnight\b|day\b|"
    r"summer\b|winter\b|spring\b|autumn\b|monsoon\b|week\b|month\b|year\b)[a-z]{3,}\b",
    re.IGNORECASE,
)

_TANGLISH_BIRTH_PLACE_RE = re.compile(
    r"(?:\b[a-zA-Z]{3,}(?:-| )la[ \t]+(?:piran|poran|pirand|porand|piranth|poranth)\w*|"
    r"\b(?:piran|poran|pirand|porand|piranth|poranth)\w*[ \t]+[a-zA-Z]{3,}(?:-| )la\b)",
    re.IGNORECASE,
)

_NON_PLACE_TA = "|".join(
    (*birth_guard.NON_PLACE_TA_LOCATIVES, "மாதத்தில்", "வருடத்தில்")
)
_TAMIL_BIRTH_PLACE_RE = re.compile(
    rf"(?!(?:{_NON_PLACE_TA})\b)"
    r"[\u0B80-\u0BFF]+(?:யில்|இல்)[ \t]+(?:பிறந்தேன்|பிறந்தார்|பிறந்தது)"
)

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।])([ \t]+)")
_CLAUSE_SPLIT_RE = re.compile(r"(?<=[,;])([ \t]+)")


@dataclass(frozen=True, slots=True)
class ScrubResult:
    """Result of scrubbing text for the Mem0 memory writer."""

    text: str
    redacted_kinds: tuple[str, ...]
    changed: bool


def _scrub_api_secrets(text: str, kinds: list[str]) -> str:
    def _sub_kv(match: re.Match[str]) -> str:
        kinds.append("secret")
        return f"{match.group(1)}{match.group(2)}{memory_card.HIDDEN}"

    out = _KV_SECRET_RE.sub(_sub_kv, text)

    def _sub_tok(_match: re.Match[str]) -> str:
        kinds.append("secret")
        return memory_card.HIDDEN

    return _API_TOKEN_RE.sub(_sub_tok, out)


def _scrub_otps_and_secrets(text: str, kinds: list[str]) -> str:
    # Classify what memory_card.mask_secrets is about to hide before replacing digits.
    has_otp_hint = bool(_OTP_DETECT_RE.search(text))
    has_non_otp_hint = bool(_NON_OTP_SECRET_DETECT_RE.search(text))
    masked = memory_card.mask_secrets(text)
    if masked != text:
        if has_otp_hint:
            kinds.append("otp")
        if has_non_otp_hint or not has_otp_hint:
            kinds.append("secret")

    def _sub_prefix(match: re.Match[str]) -> str:
        kinds.append("otp")
        return f"{match.group(1)}{memory_card.HIDDEN}"

    def _sub_suffix(match: re.Match[str]) -> str:
        kinds.append("otp")
        return f"{memory_card.HIDDEN}{match.group(2)}"

    out = _OTP_KEY_THEN_DIGITS_RE.sub(_sub_prefix, masked)
    out = _TAMIL_OTP_KEY_THEN_DIGITS_RE.sub(_sub_prefix, out)
    out = _BARE_CODE_THEN_DIGITS_RE.sub(_sub_prefix, out)
    out = _DIGITS_THEN_OTP_KEY_RE.sub(_sub_suffix, out)
    out = _DIGITS_THEN_THE_CODE_RE.sub(_sub_suffix, out)
    return out


def _scrub_emails(text: str, kinds: list[str]) -> str:
    def _sub_email(_match: re.Match[str]) -> str:
        kinds.append("email")
        return EMAIL_HIDDEN

    return _EMAIL_RE.sub(_sub_email, text)


def _scrub_phones(text: str, kinds: list[str]) -> str:
    def _sub_phone(match: re.Match[str]) -> str:
        raw = match.group(0)
        digits = re.sub(r"\D", "", raw)
        if raw.startswith("+"):
            if not (8 <= len(digits) <= 15):
                return raw
        elif not (10 <= len(digits) <= 12):
            return raw

        prefix = text[max(0, match.start() - 8):match.start()]
        if _CURRENCY_PREFIX_RE.search(prefix):
            return raw

        kinds.append("phone")
        return PHONE_HIDDEN

    return _PHONE_RE.sub(_sub_phone, text)


def _has_supplemental_birth_clause(clause: str) -> bool:
    # Mask already-inserted placeholders so the word "birth" inside "[birth details hidden]"
    # cannot match later non-birth clauses such as "I live in Chennai."
    check = clause.replace(birth_guard.HIDDEN, " ")
    if _BDAY_WORD_RE.search(check) and _BDAY_DATE_RE.search(check):
        return True
    if _LOWERCASE_BIRTH_PLACE_RE.search(check):
        return True
    if _TANGLISH_BIRTH_PLACE_RE.search(check):
        return True
    if _TAMIL_BIRTH_PLACE_RE.search(check):
        return True
    return False


_BIRTH_SENTINEL = "\x00ANRIL_BH\x00"


def _scrub_birth_details(text: str, kinds: list[str]) -> str:
    # Protect any already-inserted "[birth details hidden]" markers so re-scrubbing is strictly idempotent
    # (otherwise the word "birth" inside the marker matches a following "in <City>" sentence).
    had_sentinel = birth_guard.HIDDEN in text
    working = text.replace(birth_guard.HIDDEN, _BIRTH_SENTINEL) if had_sentinel else text
    stripped = birth_guard.strip_birth_text(working)
    out = working if stripped is None else stripped
    if out != working:
        kinds.append("birth_details")
        if not out and working.strip():
            out = birth_guard.HIDDEN

    def _sub_inline(_match: re.Match[str]) -> str:
        kinds.append("birth_details")
        return birth_guard.HIDDEN

    out = _INLINE_BIRTH_FIELD_RE.sub(_sub_inline, out)

    lines = out.split("\n")
    for li, line in enumerate(lines):
        sentences = _SENTENCE_SPLIT_RE.split(line)
        for si in range(0, len(sentences), 2):
            clauses = _CLAUSE_SPLIT_RE.split(sentences[si])
            changed_clause = False
            for ci in range(0, len(clauses), 2):
                if _has_supplemental_birth_clause(clauses[ci]):
                    clauses[ci] = birth_guard.HIDDEN
                    kinds.append("birth_details")
                    changed_clause = True
            if changed_clause:
                joined = "".join(clauses)
                joined = re.sub(
                    re.escape(birth_guard.HIDDEN) + r"(?:[,;]?[ \t]*" + re.escape(birth_guard.HIDDEN) + r")+",
                    birth_guard.HIDDEN,
                    joined,
                )
                joined = re.sub(re.escape(birth_guard.HIDDEN) + r"[ \t]*[,;]", birth_guard.HIDDEN, joined)
                sentences[si] = joined
        lines[li] = "".join(sentences)

    out = "\n".join(lines)
    if had_sentinel:
        out = out.replace(_BIRTH_SENTINEL, birth_guard.HIDDEN)
    out = re.sub(
        re.escape(birth_guard.HIDDEN) + r"(?:[ \t]+" + re.escape(birth_guard.HIDDEN) + r")+",
        birth_guard.HIDDEN,
        out,
    )
    return out


def scrub_for_memory_writer(text: str) -> ScrubResult:
    """Scrub PII, secrets, phones, OTPs, emails, and sensitive birth details before Mem0 queueing.

    Non-sensitive life facts (names, cities, jobs, relationships, preferences, and
    ordinary dates or numbers such as salaries, school classes, or years) remain intact.
    """
    if not isinstance(text, str) or not text:
        return ScrubResult(text=text or "", redacted_kinds=(), changed=False)

    kinds: list[str] = []
    out = _scrub_api_secrets(text, kinds)
    out = _scrub_otps_and_secrets(out, kinds)
    out = _scrub_emails(out, kinds)
    out = _scrub_phones(out, kinds)
    out = _scrub_birth_details(out, kinds)

    deduped_kinds = tuple(dict.fromkeys(kinds))
    return ScrubResult(text=out, redacted_kinds=deduped_kinds, changed=(out != text))


def scrub_exchange_for_memory_writer(
    user_message: str,
    assistant_message: str,
) -> tuple[str, str, tuple[str, ...]]:
    """Scrub both turns of an exchange before queueing or dispatching to a memory writer."""
    user_res = scrub_for_memory_writer(user_message)
    assistant_res = scrub_for_memory_writer(assistant_message)
    kinds = tuple(dict.fromkeys((*user_res.redacted_kinds, *assistant_res.redacted_kinds)))
    return user_res.text, assistant_res.text, kinds


def safe_log_summary(redacted_kinds: tuple[str, ...]) -> str:
    """Format redaction metadata for logs without exposing raw PII or message text."""
    if not redacted_kinds:
        return "redacted=none"
    return f"redacted={','.join(redacted_kinds)}"
