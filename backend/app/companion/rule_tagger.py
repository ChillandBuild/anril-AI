"""One-shot LLM rule tagging when character rules are saved. Platform code, no domain words.

Why: characters with up to 40 rules waste prompt tokens sending rules for unrelated topics.
Tagging once on save keeps the live reply path free of extra AI calls; any omitted rule or bad
tag safely falls back to ["always"].
"""
import asyncio
import json
import logging

from app.companion import chip_repeats, store
from app.companion.rule_router import ALWAYS
from app.services import ai_reply

logger = logging.getLogger(__name__)

LLM_PURPOSE = "companion_rule_tags"
MAX_TOKENS = 600
_tasks: set[asyncio.Task] = set()

TAG_PROMPT = """You sort a chatbot's rules by when they are needed. For each numbered rule, give the topics it is ONLY needed for, from this list: {topics}. If a rule is about tone, language, safety, honesty, format, greetings, or could matter for any message, its tag is "always". When unsure, use "always".
Answer with ONE JSON object and nothing else: {"tags": [["always"], ["marriage"], ["health", "money"], ...]}, one list per rule, in order.
Rules:
{rules}"""


def _default_tags(rules: list[str]) -> list[dict]:
    return [{"rule": rule, "tags": [ALWAYS]} for rule in rules]


def parse_tags(raw: str, rules: list[str], topics: list[str]) -> list[dict]:
    """Parse JSON `{"tags": [...]}` into `[{"rule": text, "tags": [...]}]` in rule order.
    Why: unknown tags, missing entries or malformed JSON must never drop a rule, so they become ["always"].
    Example: parse_tags('{"tags": [["marriage"], ["bad"]]}', ['r1', 'r2'], ['marriage'])
    -> [{'rule': 'r1', 'tags': ['marriage']}, {'rule': 'r2', 'tags': ['always']}]."""
    if not rules:
        return []
    start = (raw or "").find("{")
    if start == -1:
        return _default_tags(rules)
    try:
        data, _ = json.JSONDecoder().raw_decode(raw[start:])
    except ValueError:
        return _default_tags(rules)
    if not isinstance(data, dict) or not isinstance(data.get("tags"), list):
        return _default_tags(rules)

    allowed = {ALWAYS} | set(topics)
    raw_lists = data["tags"]
    out: list[dict] = []
    for i, rule in enumerate(rules):
        entry = raw_lists[i] if i < len(raw_lists) else None
        clean: list[str] = []
        if isinstance(entry, list):
            for tag in entry:
                if isinstance(tag, str) and tag in allowed and tag not in clean:
                    clean.append(tag)
        out.append({"rule": rule, "tags": clean or [ALWAYS]})
    return out


async def tag_rules(tenant_id: str, rules: list[str], topics: list[str]) -> list[dict]:
    """Tag `rules` using `ai_reply._llm_chat` (temperature=0.0). Never raises; failures fall back to ["always"].
    Example: await tag_rules('t1', ['Be kind.'], ['marriage']) -> [{'rule': 'Be kind.', 'tags': ['always']}]."""
    if not rules:
        return []
    numbered = "\n".join(f"{i}. {rule}" for i, rule in enumerate(rules, 1))
    prompt = TAG_PROMPT.replace("{topics}", ", ".join(topics)).replace("{rules}", numbered)
    try:
        raw = await ai_reply._llm_chat(
            [{"role": "user", "content": prompt}],
            max_tokens=MAX_TOKENS,
            tenant_id=tenant_id,
            purpose=LLM_PURPOSE,
            temperature=0.0,
        )
        return parse_tags(raw or "", rules, topics)
    except Exception as exc:
        logger.warning("companion rule tagging failed (%s)", type(exc).__name__)
        return _default_tags(rules)


def schedule_tagging(tenant_id: str, companion_id: str, rules: list[str]) -> None:
    """Tag `rules` in the background and persist `rule_tags` on the companion row without blocking the request.
    Example: schedule_tagging('t1', 'c1', ['Be kind.']) -> launches asyncio task."""
    async def _run():
        tagged = await tag_rules(tenant_id, rules, list(chip_repeats.TOPIC_NAMES))
        await store.update_companion(tenant_id, companion_id, {"rule_tags": tagged})

    def _done(task: asyncio.Task) -> None:
        _tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            logger.warning("companion %s: rule tagging background task failed (%s)", companion_id, type(exc).__name__)

    try:
        task = asyncio.get_running_loop().create_task(_run())
    except RuntimeError:
        return
    _tasks.add(task)
    task.add_done_callback(_done)
