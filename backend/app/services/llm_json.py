"""One model call that must answer with a JSON object, on the tenant's own reply model."""
import json
import logging
import re

from app.services.knowledge_docs import KnowledgeError

logger = logging.getLogger(__name__)

_PURPOSE = "knowledge_sort"  # usage-metering label; kept so existing usage rows stay comparable
NO_MODEL_MESSAGE = "Anril couldn't run this check because no AI model is set up for your account."


class SortError(KnowledgeError):
    """Name kept from the old file sorter; its only caller now is the consistency check."""
    message = "Anril couldn't finish this check. Try again."


class UnreadableResultError(SortError):
    """Neither model answer was a readable JSON object. cut_off: the last answer stopped
    mid-object, i.e. it ran out of answer room rather than being nonsense."""
    message = "Anril couldn't read the AI's answer. Try again."

    def __init__(self, message: str | None = None, *, cut_off: bool = False):
        super().__init__(message)
        self.cut_off = cut_off


def _unfenced(raw: str | None) -> str:
    return re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.IGNORECASE)


def _looks_cut_off(raw: str | None) -> bool:
    """An object was started and never closed: the answer hit its token cap. Decided by walking
    the braces (ignoring those inside strings), not by the last character: an answer cut right
    after an inner "}" must still count, or the failure kind would flip from try to try and the
    sort gate would never see the same failure twice."""
    text = _unfenced(raw)
    depth, in_string, escaped, opened = 0, False, False, False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = opened  # quotes only matter once an object has started
        elif ch == "{":
            depth, opened = depth + 1, True
        elif ch == "}" and depth:
            depth -= 1
    return opened and (depth > 0 or in_string)


def _parse_json(raw: str | None) -> dict:
    text = _unfenced(raw)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in model output")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("model output is not a JSON object")
    return data


async def llm_json(system: str, user: str, *, tenant_id: str, max_tokens: int) -> dict:
    """Call the tenant's own reply model and parse a JSON object, retrying once on a
    parse failure. Every provider is reached through _llm_chat so its per-provider
    quirks (Gemini thinking level, GPT-5 reasoning params) are already handled."""
    from app.services.ai_reply import _llm_chat

    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    raw = None
    for attempt in range(2):
        try:
            raw = await _llm_chat(
                messages, max_tokens=max_tokens, tenant_id=tenant_id, purpose=_PURPOSE, temperature=0.1
            )
        except RuntimeError as e:
            if "not configured" in str(e):
                raise SortError(NO_MODEL_MESSAGE) from e
            raise
        try:
            return _parse_json(raw)
        except (ValueError, json.JSONDecodeError) as e:
            logger.warning(
                f"knowledge_sort: unparseable model output (attempt {attempt + 1}, {len(raw or '')} chars, "
                f"cap {max_tokens} tokens) for tenant {tenant_id}: {e}"
            )
            messages = messages + [
                {"role": "assistant", "content": raw or ""},
                {"role": "user", "content": "That was not valid JSON. Reply again with only the JSON object."},
            ]
    raise UnreadableResultError(cut_off=_looks_cut_off(raw))
