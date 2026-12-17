"""The one AI call for a typed message. It only picks from the list of actions and copies out the owner's
words; it never changes anything and never writes a fact. A second call words the answer, only for a
question about the numbers."""
import asyncio
import json
import logging
from dataclasses import dataclass, field

from app.owner_wa.actions import ACTIONS, offered
from app.owner_wa.actions.base import Owner, text_param
from app.services.reports_common import today_ist

logger = logging.getLogger(__name__)

PURPOSE = "owner_whatsapp"
MAX_CALLS = 8

SYSTEM = """You turn a business owner's WhatsApp message into calls to the tools below. Today is {today} (India).
The message may be English, Tamil, or Tamil in English letters (Tanglish), with spelling slips.
- Call one tool for every separate thing they ask for, in their order. "biryani over, parotta now 25" is two calls.
- For an item, "over", "finished" and "theendhiduchu" mean sold out. "X now 25", "X 25 rupees", "X rate 25" and "X vilai 25" are a price. "20 X came" or "20 X vandhuruchu" is new stock. "only 20 X left" is the stock now.
- Copy names, replies, notes and answers exactly as they wrote them. Never invent a name, number, price or message.
- If you can't tell which tool or number they mean, call ask_owner with one short question in their language.
- If it is not about running this business in Anril, or no tool fits, call not_possible.
- A refund, or giving money back to a customer, is not a payment received: call not_possible.
- Earlier messages are only for understanding words like "that one". Never repeat an earlier request."""

ASK_OWNER = {"type": "function", "function": {
    "name": "ask_owner", "description": "Ask the owner one short question when the message is unclear.",
    "parameters": {"type": "object", "properties": {"question": text_param("One short question")}, "required": ["question"]}}}
NOT_POSSIBLE = {"type": "function", "function": {
    "name": "not_possible", "description": "The message asks for something none of the tools can do, or is just chat.",
    "parameters": {"type": "object", "properties": {}}}}


@dataclass
class Picked:
    actions: list[tuple[str, dict]] = field(default_factory=list)
    report: tuple[str, dict] | None = None
    question: str = ""


class NoAi(Exception):
    """This business has no AI key, or the AI didn't answer."""


async def pick(o: Owner, text: str, earlier: list[tuple[str, str]]) -> Picked:
    from app.routes.ask import _tools_for
    from app.services.ai_reply import DEFAULT_REPLY_MODEL, _llm_chat_with_tools
    actions = await asyncio.to_thread(offered, o)
    reports = _tools_for(o.ctx()) if o.can("analytics.view") else []   # the dashboard's Ask page takes the same
    report_names = {t["function"]["name"] for t in reports}
    messages = [{"role": "system", "content": SYSTEM.format(today=f"{today_ist():%A %Y-%m-%d}")}]
    if earlier:
        said = "\n".join(f"{'Owner' if who == 'in' else 'You'}: {words}" for who, words in earlier)
        messages.append({"role": "system", "content": f"Earlier messages:\n{said}"})
    messages.append({"role": "user", "content": text})
    try:
        _, calls = await _llm_chat_with_tools(messages, [a.tool() for a in actions] + reports + [ASK_OWNER, NOT_POSSIBLE],
                                              max_tokens=700, tenant_id=o.tenant_id, purpose=PURPOSE,
                                              model=DEFAULT_REPLY_MODEL, fallback=True)
    except Exception as e:
        logger.warning("owner_wa: the AI pick failed for tenant %s: %s", o.tenant_id, type(e).__name__)
        raise NoAi() from e
    out, allowed = Picked(), {a.name for a in actions}
    for call in (calls or [])[:MAX_CALLS]:
        func = call.get("function") or {}
        name = func.get("name")
        try:
            args = json.loads(func.get("arguments") or "{}")
        except (ValueError, TypeError):
            args = {}
        args = args if isinstance(args, dict) else {}
        if name in allowed and name in ACTIONS:         # a tool this business was not offered is never run
            if (name, args) not in out.actions:
                out.actions.append((name, args))
        elif name in report_names and not out.report:
            out.report = (name, args)
        elif name == "ask_owner":
            out.question = str(args.get("question") or "").strip()[:300]
    return out


async def answer(o: Owner, question: str, report: tuple[str, dict]) -> str:
    """The numbers come from the Reports page's own function; the AI only puts them in a sentence."""
    from app.routes.ask import _ANSWER_SYSTEM_PROMPT, _UNANSWERABLE, _dispatch, _for_model
    from app.services.ai_reply import DEFAULT_REPLY_MODEL, _llm_chat
    name, args = report
    data = await _dispatch(name, o.tenant_id, args, o.ctx())
    if data is None:
        return _UNANSWERABLE
    said = await _llm_chat(
        [{"role": "system", "content": _ANSWER_SYSTEM_PROMPT},
         {"role": "user", "content": f"Question: {question}\n\nData: {json.dumps(_for_model(data), default=str)}"}],
        max_tokens=200, tenant_id=o.tenant_id, purpose=PURPOSE, temperature=0.1, model=DEFAULT_REPLY_MODEL, fallback=True)
    return (said or "").strip() or _UNANSWERABLE
