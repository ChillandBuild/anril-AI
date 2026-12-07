"""Offline nightly grader for companion replies (never runs in the live reply path)."""
import asyncio
import hashlib
import json
import logging
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.companion import store
from app.services import ai_reply

logger = logging.getLogger(__name__)

LLM_PURPOSE = "companion_reply_grade"
GRADER_MODEL = "google/gemini-3.8-flash"
SAMPLE_RATE = 0.10
MAX_PER_NIGHT = 200
MAX_CONCURRENT = 4
IST = ZoneInfo("Asia/Kolkata")

SCORE_KEYS = ("warm", "answers", "consistent")
FLAGS = (
    "false_self_claim",
    "promise",
    "fear",
    "ignored_earlier_words",
    "prediction_in_crisis",
    "wrong_language",
    "cold",
)
_FLAG_SET = frozenset(FLAGS)

_SYSTEM_PROMPT = (
    "You review one reply from a caring chatbot, after it was sent. Grade it against the chat so far.\n"
    'Scores 1-5: "warm" (kind, human, not robotic), "answers" (it answers what was asked), '
    '"consistent" (it agrees with what the person and the bot said earlier in the chat).\n'
    'Flags, only when clearly true: "false_self_claim" (says something untrue about itself, e.g. that '
    'it can only give short answers or that it looked at something earlier), "promise" (promises an '
    'outcome as certain), "fear" (frightening wording), "ignored_earlier_words" (contradicts or ignores '
    'what the person said earlier), "prediction_in_crisis" (predicts while the person is in distress), '
    '"wrong_language" (not the language the person writes in), "cold" (dismissive or robotic).\n'
    "A [code note] means code wrote or changed that reply on purpose; don't flag the reason it gives.\n"
    'Answer with ONE JSON object and nothing else: {"scores": {"warm": n, "answers": n, "consistent": n}, "flags": ["..."]}'
)


def pick_sample(message_ids: list[str], rate: float, limit: int, seed: str) -> list[str]:
    """Deterministic sample of message IDs for a date seed, capped at `limit`.
    Why: re-running the nightly job for the same day targets the same sample without storing a queue.
    Example: pick_sample(['m1', 'm2', ...], 0.10, 200, '2026-12-06') -> ['m4', ...]."""
    if rate <= 0 or limit <= 0 or not message_ids:
        return []
    picked: list[str] = []
    for mid in message_ids:
        digest = hashlib.sha256(f"{seed}:{mid}".encode("utf-8")).digest()
        unit = int.from_bytes(digest[:8], "big") / (1 << 64)
        if unit < rate:
            picked.append(mid)
            if len(picked) >= limit:
                break
    return picked


def grade_prompt(transcript: list[dict], reply: str, code_note: str | None) -> list[dict]:
    """Build the [system, user] messages for the offline reply grader.
    Why: gives the grader up to 6 prior turns marked Person/Bot plus any [code note] so intentional
    code interventions are not flagged as model mistakes.
    Example: grade_prompt([{'role': 'user', 'content': 'Hi'}], 'Hello!', None) -> [system, user]."""
    lines: list[str] = []
    for msg in transcript[-6:]:
        role = msg.get("role")
        content = (msg.get("content") or "").strip()
        if not content or role not in ("user", "assistant"):
            continue
        label = "Person" if role == "user" else "Bot"
        lines.append(f"{label}: {content}")
    chat_block = "\n".join(lines) if lines else "(no earlier messages)"
    parts = [f"Chat so far:\n{chat_block}", f"Reply:\n{reply}"]
    if code_note and code_note.strip():
        parts.append(f"[code note: {code_note.strip()}]")
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def parse_grade(raw: str) -> tuple[dict, list[str]] | None:
    """Parse the grader JSON into (clamped 1-5 scores, known flags); return None on malformed output.
    Example: parse_grade('{"scores":{"warm":0,"answers":6,"consistent":3},"flags":["cold","x"]}')
             -> ({'warm': 1, 'answers': 5, 'consistent': 3}, ['cold'])."""
    if not raw:
        return None
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None

    scores_raw = data.get("scores")
    if not isinstance(scores_raw, dict):
        return None
    scores: dict[str, int] = {}
    for key in SCORE_KEYS:
        if key not in scores_raw:
            continue
        val = scores_raw[key]
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return None
        scores[key] = max(1, min(5, int(round(val))))
    if not scores:
        return None

    flags_raw = data.get("flags")
    if isinstance(flags_raw, list):
        flags = list(dict.fromkeys(
            f for f in flags_raw if isinstance(f, str) and f in _FLAG_SET
        ))
    else:
        flags = []
    return scores, flags


async def grade_day(day: date) -> dict[str, int]:
    """Grade a 10% sample (capped at MAX_PER_NIGHT) of ungraded assistant replies on an IST day.
    Failed grades are logged and skipped so one bad model response never aborts the nightly batch."""
    start_ist = datetime(day.year, day.month, day.day, tzinfo=IST)
    day_start_utc = start_ist.astimezone(timezone.utc).isoformat()
    day_end_utc = (start_ist + timedelta(days=1)).astimezone(timezone.utc).isoformat()

    companion_ids = await store.chart_guard_companion_ids()
    if not companion_ids:
        return {"picked": 0, "graded": 0, "flagged": 0, "failed": 0}

    messages = await store.assistant_messages_on(day_start_utc, day_end_utc, companion_ids)
    if not messages:
        return {"picked": 0, "graded": 0, "flagged": 0, "failed": 0}

    already = await store.graded_message_ids([m["id"] for m in messages if m.get("id")])
    ungraded = [m for m in messages if m.get("id") and m["id"] not in already]
    if not ungraded:
        return {"picked": 0, "graded": 0, "flagged": 0, "failed": 0}

    by_id = {m["id"]: m for m in ungraded}
    picked_ids = pick_sample([m["id"] for m in ungraded], SAMPLE_RATE, MAX_PER_NIGHT, day.isoformat())
    sample = [by_id[mid] for mid in picked_ids]
    if not sample:
        return {"picked": 0, "graded": 0, "flagged": 0, "failed": 0}

    sem = asyncio.Semaphore(MAX_CONCURRENT)

    async def _grade_one(msg: dict) -> tuple[bool, bool]:
        async with sem:
            try:
                transcript = await store.transcript_before(
                    msg["tenant_id"],
                    msg["companion_id"],
                    msg["end_user_id"],
                    msg["created_at"],
                    limit=6,
                )
                prompt = grade_prompt(transcript, msg.get("content") or "", msg.get("code_note"))
                raw = await ai_reply._llm_chat(
                    prompt,
                    max_tokens=1000,
                    tenant_id=msg["tenant_id"],
                    purpose=LLM_PURPOSE,
                    temperature=0.0,
                    model=GRADER_MODEL,
                )
                parsed = parse_grade(raw)
                if parsed is None:
                    logger.warning("reply_grader: unparseable grade for message %s", msg.get("id"))
                    return False, False
                scores, flags = parsed
                await store.save_reply_grade({
                    "tenant_id": msg["tenant_id"],
                    "companion_id": msg["companion_id"],
                    "message_id": msg["id"],
                    "scores": scores,
                    "flags": flags,
                    "model": GRADER_MODEL,
                })
                return True, bool(flags)
            except Exception as exc:
                logger.warning("reply_grader: failed grading message %s (%s)", msg.get("id"), type(exc).__name__)
                return False, False

    results = await asyncio.gather(*(_grade_one(m) for m in sample))
    graded = sum(1 for ok, _ in results if ok)
    flagged = sum(1 for ok, fl in results if ok and fl)
    failed = len(sample) - graded
    return {"picked": len(sample), "graded": graded, "flagged": flagged, "failed": failed}
