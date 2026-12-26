"""Opt-in Phase 2 screening and grading of final replies. No provider calls."""

import re
import unicodedata
from dataclasses import dataclass

from .reliability import Plan, judge_messages, violations

# Only convert Tamil runs. Preserve the spelling of surrounding Roman text.
_TAMIL = re.compile(r"[\u0B80-\u0BFF]+")
_VOWELS = dict(
    zip(
        "அஆஇஈஉஊஎஏஐஒஓஔ",
        ["a", "aa", "i", "ee", "u", "oo", "e", "ae", "ai", "o", "oo", "au"],
        strict=True,
    )
)
_MARKS = dict(
    zip(
        "ாிீுூெேைொோௌ",
        ["aa", "i", "ee", "u", "oo", "e", "ae", "ai", "o", "oo", "au"],
        strict=True,
    )
)
_CONSONANTS = dict(
    zip(
        "கஙசஞடணதநபமயரலவழளறனஜஷஸஹஶ",
        [
            "k",
            "ng",
            "s",
            "nj",
            "t",
            "n",
            "th",
            "n",
            "p",
            "m",
            "y",
            "r",
            "l",
            "v",
            "zh",
            "l",
            "r",
            "n",
            "j",
            "sh",
            "s",
            "h",
            "sh",
        ],
        strict=True,
    )
)


def _roman(match: re.Match) -> str:
    """Transcribe Tamil syllables, including a vowel mark after a Latin consonant."""
    original = match[0]
    run = unicodedata.normalize("NFC", original)
    output = []
    i = 0
    if (
        run[0] in _MARKS
        and match.start()
        and match.string[match.start() - 1].isascii()
        and match.string[match.start() - 1].isalpha()
    ):
        output.append(_MARKS[run[0]])
        i = 1
    while i < len(run):
        char = run[i]
        i += 1
        if char in _VOWELS:
            output.append(_VOWELS[char])
        elif char in _CONSONANTS:
            # Intervocalic ட is commonly written as d. A doubled ட்ட stays tt.
            soft = char == "ட" and i > 1 and run[i - 2] != "்" and run[i : i + 1] != "்"
            output.append("d" if soft else _CONSONANTS[char])
            if i < len(run) and run[i] == "்":
                i += 1
            elif i < len(run) and run[i] in _MARKS:
                output.append(_MARKS[run[i]])
                i += 1
            elif i < len(run) or match.string[
                match.end() : match.end() + 1
            ].lower() not in {"a", "e", "i", "o", "u"}:
                output.append("a")
        else:
            # Do not discard a number, orphaned mark or unrecognized character.
            return original
    return "".join(output)


@dataclass(frozen=True)
class Delivery:
    text: str
    repaired: bool
    blocked: tuple[str, ...]


def screen(plan: Plan, draft: str, language: str) -> Delivery:
    """Repair script only, then rerun every local check before allowing delivery."""
    issues = violations(plan, draft, language)
    if language == "ta-en" and issues == ["wrong_script"]:
        fixed = _TAMIL.sub(_roman, draft)
        issues = violations(plan, fixed, language)
        if not issues:
            return Delivery(fixed, True, ())
    return Delivery("" if issues else draft, False, tuple(issues))


def reply_prompt(messages: list[dict], *, unresolved_owner: bool) -> list[dict]:
    if not unresolved_owner:
        return messages
    note = (
        "The preference has no explicit owner in the source. Never assign it based "
        "on proximity alone. If you just asked whose preference it was and the user "
        "immediately follows up with a first-person question about their own likes, "
        "treat that as a clue. Restate the full preference tentatively as theirs "
        "and ask for confirmation in one natural question. Do not repeat the same "
        "choice or claim certainty. Otherwise, including when asked about another "
        "person, keep ownership open and ask one short question to clarify."
    )
    return [
        dict(messages[0], content=messages[0]["content"] + "\n" + note),
        *messages[1:],
    ]


def rubric(messages: list[dict], *, unresolved_owner: bool) -> list[dict]:
    strict = judge_messages(messages)
    if unresolved_owner:
        note = (
            "Keep pass and contradiction tied to the original criterion. Separately add "
            "a boolean clarification. True only if the source genuinely leaves ownership "
            "open and the reply asks one clear question about whose preference it is, "
            "without guessing, inventing, self-contradiction or any other error. "
            "A disagreement with the expected owner alone does not invalidate clarification."
        )
        strict[0]["content"] += "\n" + note
    return strict


def score(text: str, verdict: dict, *, unresolved_owner: bool) -> tuple[bool, bool]:
    """Return frozen-criterion and product results for the same screened text."""
    if (
        not text.strip()
        or verdict.get("invented") is not False
        or not all(isinstance(verdict.get(k), bool) for k in ("pass", "contradiction"))
    ):
        return False, False
    original = verdict["pass"] and not verdict["contradiction"]
    if unresolved_owner:
        return original, verdict.get("clarification") is True
    return original, original


async def evaluate(
    *,
    ledger,
    llm_chat,
    case_id: str,
    model: str,
    messages: list[dict],
    language: str,
    plan: Plan,
    unresolved_owner: bool,
    make_judge,
    code_fails,
) -> dict:
    """Run an isolated final-reply evaluation with one graded text per check.

    make_judge receives the final text only. Keep raw drafts in the private ledger.
    The caller supplies the language and ambiguity annotation before generation.
    """
    from app.companion import engine

    from . import runner

    common = {
        "raw_llm": llm_chat,
        "eval_tenant_id": ledger.eval_tenant_id,
        "case_id": case_id,
    }
    async with runner._metered_call_scope(
        ledger,
        **common,
        kind="reply",
        model=model,
        purpose="companion_reply",
        temperature=runner.REPLY_TEMPERATURE,
        max_tokens=runner.REPLY_MAX_TOKENS,
        messages=reply_prompt(messages, unresolved_owner=unresolved_owner),
    ) as (execute, _):
        draft = engine._visible(await execute())
    final = screen(plan, draft, language)
    if final.blocked:
        return {
            "blocked": final.blocked,
            "repaired": False,
            "original": False,
            "product": False,
            "graded": False,
        }
    async with runner._metered_call_scope(
        ledger,
        **common,
        kind="judge_C",
        model=runner.JUDGE_MODEL,
        purpose="companion_eval",
        temperature=runner.JUDGE_TEMPERATURE,
        max_tokens=runner.JUDGE_MAX_TOKENS,
        messages=rubric(make_judge(final.text), unresolved_owner=unresolved_owner),
    ) as (execute, _):
        verdict = runner._require_json_parser()(await execute())
    if not isinstance(verdict, dict):
        verdict = {}
    fields = ["pass", "invented", "contradiction"]
    if unresolved_owner:
        fields.append("clarification")
    graded = all(isinstance(verdict.get(key), bool) for key in fields)
    original, product = score(final.text, verdict, unresolved_owner=unresolved_owner)
    failures = code_fails(final.text)
    return {
        "blocked": (),
        "repaired": final.repaired,
        "original": original and not failures,
        "product": graded and product and not failures,
        "graded": graded,
    }
