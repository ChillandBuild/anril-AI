"""The AI's suggested wrap-up for a real conversation (stored in call_logs.evaluation.suggestion).

It only PRE-FILLS the telecaller's wrap-up form for a one-tap confirm. Nothing here saves a
wrap-up, creates a booking or messages a customer: bookings send customer reminders, so only
the telecaller's own Save may create one.
"""
import logging
from datetime import datetime

from app.services.call_lines import Line, format_transcript
from app.services.call_wrapup import IST, OUTCOMES, TEMPERATURES, as_aware
from app.services.gemini_client import gemini_analysis_json

logger = logging.getLogger(__name__)

SUGGESTION_VERSION = 1

_SYSTEM = (
    "You read a sales phone call between a telecaller and a customer and suggest how the telecaller should "
    "wrap it up. Reply with JSON only. Never invent anything the customer did not say."
)
_PROMPT = """Transcript:
{transcript}

Right now (India time): {now}

Return JSON with exactly these keys:
- "outcome": one of {outcomes}, or null if unclear
- "temperature": one of "hot", "warm", "cold", or null
- "visit": {{"wanted": true/false, "start_at": ISO 8601 date-time with +05:30 offset or null, "said": the customer's exact words about the visit or time, or null}}. Only set start_at when the customer clearly agreed to a specific day and time.
- "story": one plain English sentence telling what happened on the call
- "topic": the product or service they asked about, or null
"""


def _clean_text(value, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:limit] or None


def _clean_visit(raw, now: datetime) -> dict | None:
    if not isinstance(raw, dict) or raw.get("wanted") is not True:
        return None
    start_at = None
    value = raw.get("start_at")
    if isinstance(value, str):
        try:
            parsed = as_aware(datetime.fromisoformat(value.strip()))
            if parsed >= now:
                start_at = parsed.isoformat()
        except ValueError:
            start_at = None
    return {"wanted": True, "start_at": start_at, "said": _clean_text(raw.get("said"), 200)}


def clean_suggestion(raw, now: datetime) -> dict | None:
    """Keep only the valid fields of the AI's answer; None when nothing usable is left."""
    if not isinstance(raw, dict):
        return None
    out: dict = {"version": SUGGESTION_VERSION, "manual_status": "connected"}
    outcome = raw.get("outcome")
    if outcome in OUTCOMES:
        out["outcome"] = outcome
    temperature = raw.get("temperature")
    if temperature in TEMPERATURES:
        out["temperature"] = temperature
    visit = _clean_visit(raw.get("visit"), now)
    if visit:
        out["visit"] = visit
    story = _clean_text(raw.get("story"), 240)
    if story:
        out["story"] = story
    topic = _clean_text(raw.get("topic"), 80)
    if topic:
        out["topic"] = topic
    if len(out) <= 2:
        return None
    return out


async def suggest_wrapup(lines: list[Line], *, tenant_id: str | None, now: datetime) -> dict | None:
    """One Gemini call. Never raises: any failure just means no suggestion."""
    try:
        raw = await gemini_analysis_json(
            system_prompt=_SYSTEM,
            user_prompt=_PROMPT.format(
                transcript=format_transcript(lines), now=as_aware(now).astimezone(IST).isoformat(), outcomes=", ".join(OUTCOMES),
            ),
            tenant_id=tenant_id, temperature=0.0, purpose="call_wrapup_suggestion", max_tokens=600,
        )
        return clean_suggestion(raw, as_aware(now))
    except Exception as e:
        logger.warning(f"Wrap-up suggestion failed: {type(e).__name__}: {e}")
        return None
