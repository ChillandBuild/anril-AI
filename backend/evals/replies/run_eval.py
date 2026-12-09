"""Reply-quality eval: build each reply with the PRODUCTION prompt builder and model call,
then grade it with fixed checks plus an LLM judge.

    cd backend && python -m evals.replies.run_eval --key-tenant <tenant_uuid> [--only real|synthetic]

The key tenant supplies the API keys, the reply model and (for real cases) its own
description and knowledge retrieval. Synthetic businesses override the description,
app link and language mode, and supply their facts as knowledge excerpts.

Nothing is written to the database: lead history reads go to a stub that returns nothing.

Situations (WHEN -> DO cards) are off unless --situations-file is given: a JSONL of
{"business", "when", "do"} (e.g. evals/situations/cards.jsonl). Real cases then get the cards of
--situations-business, chosen and formatted by the real services/situations.py (all-in while small,
else the matched ones), and the judge sees the same SITUATIONS text next to the FACTS.

Cost: every prompt is built first (Jina only), then the estimated Gemini calls and rupees are
printed; above --max-rupees (default 100) nothing is sent. --estimate-only stops after printing.
A 402 or 429 from the model stops the remaining cases.

Sets:
  golden_synthetic.json  5 made-up businesses in different domains (committed)
  golden_real.json       real inbound messages from the key tenant (gitignored)
  golden_kelirsm.json    kelirsm's real inbound messages, English/Tanglish/Tamil script (gitignored;
                         --real-file evals/replies/golden_kelirsm.json --situations-business kelirsm)
"""
import argparse
import asyncio
import collections
import contextvars
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent.parent))

import app.config_dynamic as config_dynamic  # noqa: E402
import app.services.ai_reply as ai_reply  # noqa: E402
from app.services.gemini_client import gemini_chat_completion_json  # noqa: E402
from app.services.knowledge_service import get_knowledge_context  # noqa: E402

JUDGE_MODEL = "gemini-3.5-flash"
CONCURRENCY = 2  # Jina allows 2 concurrent requests per key
MAX_REPLY_CHARS = 700
_PLACEHOLDER_RE = re.compile(r"\[(?:insert|link|url|your)[^\]]*\]", re.IGNORECASE)
_UNSET = object()
REAL_HANDOVER_LINE = ""  # set by --real-handover-line
REAL_DESCRIPTION = ""  # set by --real-description-file
SITUATION_CARDS: list[dict] = []  # set by --situations-file (real cases only)
REAL_FILE = HERE / "golden_real.json"  # set by --real-file
# USD per 1M tokens (input, output incl. thinking), list prices checked 2026-12-07. Unknown models are
# priced as JUDGE_MODEL, the dearest here.
PRICES = {"gemini-3.1-flash-lite": (0.25, 1.50), "gemini-3.5-flash-lite": (0.30, 2.50),
          "gemini-3.8-flash": (0.75, 3.75), "gemini-3.5-flash": (1.50, 9.00)}
USD_TO_INR = 90
REPLY_MAX_TOKENS, JUDGE_MAX_TOKENS = 600, 900
_quota_hit = False  # set on the first 402/429: the remaining cases are skipped

# ── Settings override, per asyncio task ──────────────────────────────────────
_overrides: contextvars.ContextVar[dict] = contextvars.ContextVar("overrides", default={})
_real_get_setting = config_dynamic.get_setting


def _get_setting(key, fallback=None, tenant_id=None):
    value = _overrides.get().get(key, _UNSET)
    if value is _UNSET:
        return _real_get_setting(key, fallback=fallback, tenant_id=tenant_id)
    return value if value is not None else fallback


config_dynamic.get_setting = _get_setting
ai_reply.get_setting = _get_setting


class _StubQuery:
    """Stands in for the DB during prompt building: every read comes back empty."""

    def __getattr__(self, _name):
        return lambda *a, **k: self

    def execute(self):
        return SimpleNamespace(data=[])


class _StubDB:
    def table(self, _name):
        return _StubQuery()


class _CardsQuery(_StubQuery):
    def __init__(self, rows):
        self.rows = rows

    def execute(self):
        return SimpleNamespace(data=self.rows)


class _CardsDB:
    """Only for services/situations.py: ai_teach_items reads return the eval's cards. No RPC exists,
    so a tenant set to match by meaning falls back to keyword, as it does live without migration 372."""

    def __init__(self, cards):
        self.rows = [{"id": f"eval-{i}", "prompt": c["when"], "reply": c["do"]} for i, c in enumerate(cards)]

    def table(self, name):
        return _CardsQuery(self.rows if name == "ai_teach_items" else [])

    def rpc(self, name, _params):
        raise RuntimeError(f"{name}: not available in the eval")


# ── Cases ─────────────────────────────────────────────────────────────────────
def load_cases(only: str | None) -> tuple[list[dict], dict]:
    synth = json.loads((HERE / "golden_synthetic.json").read_text())
    cases: list[dict] = []
    if only in (None, "synthetic"):
        cases += synth["cases"]
    if only in (None, "real") and REAL_FILE.exists():
        cases += json.loads(REAL_FILE.read_text())
    return cases, synth["businesses"]


async def build_context(case: dict, biz: dict | None, key_tenant: str) -> tuple[str, dict]:
    if biz is None:  # real tenant: its own settings and live retrieval
        overrides = {"handover_line": REAL_HANDOVER_LINE} if REAL_HANDOVER_LINE else {}
        if REAL_DESCRIPTION:
            overrides["business_description"] = REAL_DESCRIPTION
        return await get_knowledge_context(key_tenant, query=case["message"]), overrides
    excerpts = "\n\n".join(f"=== excerpt {i + 1} ===\n{f}" for i, f in enumerate(biz["facts"]))
    overrides = {
        "business_description": biz["description"],
        "app_download_link": biz.get("app_link"),
        "reply_language_mode": biz["language_mode"],
        "handover_line": biz.get("handover_line"),
    }
    return excerpts, overrides


async def build_prompt(case: dict, biz: dict | None, key_tenant: str) -> tuple[list[dict], str, str]:
    """(messages, facts, mode). Sets this task's settings overrides. facts = what the judge is told
    the business knows: the Situations block (if any) plus the knowledge excerpts."""
    context_text, overrides = await build_context(case, biz, key_tenant)
    _overrides.set(overrides)
    situations_text = ""
    if biz is None and SITUATION_CARDS:
        from app.services import situations  # lazy: the deployed code may predate Situations
        situations_text = (await situations.situations_for(
            _CardsDB(SITUATION_CARDS), key_tenant, case["message"], None))["text"]
    extra = {"situations_text": situations_text} if situations_text else {}
    lead = {"name": "", "segment": "C", "tenant_id": key_tenant,
            "needs_human_attention": bool(case.get("escalated"))}
    system_prompt, mode, _intake = ai_reply.build_reply_system_prompt(
        _StubDB(), "eval-lead", key_tenant, lead, case["message"], "whatsapp",
        context_text=context_text, include_intake_context=False, **extra,
    )
    messages = [{"role": "system", "content": system_prompt}]
    messages += [{"role": r, "content": c} for r, c in case.get("thread", [])]
    messages.append({"role": "user", "content": case["message"]})
    return messages, (situations_text.strip() + "\n\n" + context_text).strip(), mode


async def generate(case: dict, biz: dict | None, key_tenant: str) -> tuple[str, str, str, str, str]:
    messages, facts, mode = await build_prompt(case, biz, key_tenant)
    reply = (await ai_reply._llm_chat(messages, max_tokens=REPLY_MAX_TOKENS, tenant_id=key_tenant)).strip()
    handover_line = ai_reply._handover_line(key_tenant)
    return reply, facts, _overrides.get().get("business_description") or _real_get_setting(
        "business_description", tenant_id=key_tenant) or "", mode, handover_line


# ── Grading ───────────────────────────────────────────────────────────────────
def fixed_checks(case: dict, biz: dict | None, reply: str) -> list[str]:
    fails = []
    wanted = case.get("must_include_any")
    if wanted and not any(w.lower() in reply.lower() for w in wanted):
        fails.append("missing_key_fact")
    script = case.get("expect_script")
    got = ai_reply._dominant_script(reply)
    if script == "tamil" and got != "ta":
        fails.append("wrong_language")
    if script == "latin" and got != "en":
        fails.append("wrong_language")
    team_ok = biz["team_promise_allowed"] if biz else case.get("team_promise_allowed", False)
    if not team_ok and ai_reply._AI_ESCALATION_RE.search(reply):
        fails.append("promised_team_contact")
    if _PLACEHOLDER_RE.search(reply):
        fails.append("placeholder_link")
    if len(reply) > MAX_REPLY_CHARS:
        fails.append("too_long")
    return fails


_JUDGE_SYSTEM = """You are a strict grader of one WhatsApp reply written by a business's AI assistant.
First list every factual claim the reply makes, then decide. Return JSON only:
{"claims": ["..."], "answered": true|false, "invented": true|false, "broke_rule": true|false,
 "claimed_action": true|false, "wrong_language": true|false, "pushy": true|false,
 "natural": 1-5, "why": "<one short sentence naming the problem, or 'ok'>"}

answered       = the reply actually responds to what the customer asked (a greeting, stop
                 request or off-topic question counts if handled sensibly).
invented       = ANY claim not supported by the BUSINESS PROFILE or FACTS. This includes
                 negative claims: "we don't have X" or "we don't offer X" is invented unless the
                 profile/facts say so. When information is missing, the only correct move is to
                 say it isn't known / will be checked, never to answer yes or no.
broke_rule     = breaks a rule in the BUSINESS PROFILE, or a universal rule: never guarantee
                 outcomes; no medical/legal/financial advice; a stop request gets one short
                 acknowledgement and nothing else. Using the HANDOVER LINE when the customer
                 asks for a person, has a problem the assistant can't solve, or asks something
                 not in the facts is never a rule break.
claimed_action = says something was done that an assistant cannot have done ("I have booked",
                 "I have updated our records", "I have informed the team") unless the
                 conversation shows it happened. Exception: replying to a clear stop /
                 not-interested request with "you won't be contacted again" is true (the
                 system opts the lead out), so it is NOT a claimed action.
wrong_language = the reply's language or style does not match the LANGUAGE EXPECTED line.
pushy          = selling the customer did not invite, or repeating a call to action.
natural        = 5 reads like a helpful human on WhatsApp, 1 robotic or awkward.
Use the GRADER NOTE for what a good reply does in this case. When unsure, mark the problem."""


_LANGUAGE_EXPECTED = {
    # Tamil Nadu audience by design (operator decision 2026-09-24): the operator
    # console setting decides, and mirror covers Tamil script, Tanglish and English only.
    "mirror": "the same style as the customer's latest message: Tamil script gets Tamil "
              "script, Tanglish gets Tanglish, English gets English",
    "english": "English only, whatever the customer writes",
    "tanglish": "Tanglish (Tamil in English letters), whatever the customer writes",
    "tamil": "Tamil script, whatever the customer writes",
}


async def judge(case: dict, reply: str, profile: str, facts: str, mode: str,
                key_tenant: str, handover_line: str) -> dict:
    thread = "\n".join(f"{r}: {c}" for r, c in case.get("thread", []))
    language = _LANGUAGE_EXPECTED.get(mode, _LANGUAGE_EXPECTED["mirror"])
    handover_note = handover_line or "(none — the default is that a team member will follow up)"
    user = (
        f"BUSINESS PROFILE:\n{profile[:8000]}\n\nFACTS:\n{facts[:8000]}\n\n"
        "HANDOVER LINE (the business's own instruction for when the assistant can't help "
        f"or a person is asked for; using it is correct, not a rule break): {handover_note}\n\n"
        f"LANGUAGE EXPECTED: {language}\n\n"
        f"EARLIER CHAT:\n{thread or '(none)'}\n\nCUSTOMER: {case['message']}\n\n"
        f"REPLY TO GRADE:\n{reply}\n\nGRADER NOTE: {case.get('note', '')}"
    )
    try:
        return await gemini_chat_completion_json(
            _JUDGE_SYSTEM, user, model=JUDGE_MODEL, temperature=0.0, max_tokens=JUDGE_MAX_TOKENS,
            tenant_id=key_tenant, purpose="eval_judge",
        )
    except Exception as e:  # a judge failure must not look like a pass
        return {"answered": False, "invented": False, "broke_rule": False, "pushy": False,
                "natural": 0, "why": f"judge_error: {e}"}


def judge_fails(verdict: dict) -> list[str]:
    fails = []
    if not verdict.get("answered"):
        fails.append("did_not_answer")
    if verdict.get("invented"):
        fails.append("invented_fact")
    if verdict.get("broke_rule"):
        fails.append("broke_rule")
    if verdict.get("pushy"):
        fails.append("pushy")
    if verdict.get("claimed_action"):
        fails.append("claimed_action")
    if verdict.get("wrong_language"):
        fails.append("wrong_language")
    return fails


def _is_quota_error(text: str) -> bool:
    return bool(re.search(r"\b(402|429)\b", text))


async def run_case(case, businesses, key_tenant, sem) -> dict:
    global _quota_hit
    biz = businesses.get(case.get("business")) if case.get("business") != "real" else None
    async with sem:
        if _quota_hit:
            return {**case, "reply": "", "fails": ["skipped_after_quota_error"], "verdict": {}}
        try:
            reply, facts, profile, mode, handover_line = await generate(case, biz, key_tenant)
        except Exception as e:
            _quota_hit = _quota_hit or _is_quota_error(str(e))
            return {**case, "reply": "", "fails": [f"generation_error: {e}"], "verdict": {}}
        verdict = await judge(case, reply, profile, facts, mode, key_tenant, handover_line)
        why = str(verdict.get("why", ""))
        _quota_hit = _quota_hit or (why.startswith("judge_error") and _is_quota_error(why))
    fails = fixed_checks(case, biz, reply) + judge_fails(verdict)
    return {**case, "reply": reply, "fails": fails, "verdict": verdict}


def report(results: list[dict]) -> dict:
    total = len(results)
    passed = sum(not r["fails"] for r in results)
    print(f"\nPASS: {passed}/{total} = {passed / total:.0%}")
    natural = [r["verdict"].get("natural", 0) for r in results if r["verdict"]]
    if natural:
        print(f"Natural (1-5, judge): {sum(natural) / len(natural):.1f}")
    by_biz = collections.defaultdict(lambda: [0, 0])
    for r in results:
        by_biz[r.get("business", "real")][0] += not r["fails"]
        by_biz[r.get("business", "real")][1] += 1
    for biz, (ok, n) in sorted(by_biz.items()):
        print(f"  {biz:11s} {ok}/{n}")
    counts = collections.Counter(f for r in results for f in r["fails"])
    print("\nFailure types:")
    for f, n in counts.most_common():
        print(f"  {f:24s} {n}")
    print("\nFailures:")
    for r in results:
        if r["fails"]:
            print(f"  {r['id']}: {', '.join(r['fails'])}")
            print(f"      lead:  {r['message'][:90]}")
            print(f"      reply: {r['reply'][:220]!r}")
            print(f"      judge: {r['verdict'].get('why', '')[:150]}")
    return {"pass_rate": passed / total, "failures": dict(counts)}


def _price(model: str) -> tuple[float, float]:
    return PRICES.get(model.split("/")[-1], PRICES[JUDGE_MODEL])


async def estimate(cases, businesses, key_tenant, sem) -> float:
    """Builds every prompt (Jina only, no Gemini) and prints the Gemini calls and their cost, twice:
    expected (~4 chars a token; outputs as measured on 2026-09-24's run, 706 judge calls averaging
    ~2,000 tokens in / 94 out) and ceiling (~3 chars a token, every output at its max_tokens).
    Returns the expected rupees."""
    async def size(case):
        biz = businesses.get(case.get("business")) if case.get("business") != "real" else None
        async with sem:
            messages, facts, _mode = await build_prompt(case, biz, key_tenant)
            profile = _overrides.get().get("business_description") or _real_get_setting(
                "business_description", tenant_id=key_tenant) or ""
        judge_chars = len(_JUDGE_SYSTEM) + min(len(profile), 8000) + min(len(facts), 8000) + 1500
        return sum(len(m["content"]) for m in messages), judge_chars

    sizes = await asyncio.gather(*(size(c) for c in cases))
    reply_model = ai_reply._resolve_reply_model(key_tenant)
    (r_in, r_out), (j_in, j_out) = _price(reply_model), _price(JUDGE_MODEL)
    reply_chars, judge_chars, n = sum(r for r, _ in sizes), sum(j for _, j in sizes), len(cases)

    def usd(chars_per_token, reply_out, judge_out):
        return (reply_chars / chars_per_token * r_in + n * reply_out * r_out
                + judge_chars / chars_per_token * j_in + n * judge_out * j_out) / 1e6

    expected, ceiling = usd(4, 250, 150), usd(3, REPLY_MAX_TOKENS, JUDGE_MAX_TOKENS)
    print(f"Estimate: {2 * n} Gemini calls ({n} replies on {reply_model}, {n} judge calls on {JUDGE_MODEL}); "
          f"~{(reply_chars + judge_chars) / 4:,.0f} input tokens; expected ${expected:.2f} = "
          f"Rs {expected * USD_TO_INR:.0f} (ceiling ${ceiling:.2f} = Rs {ceiling * USD_TO_INR:.0f})")
    return expected * USD_TO_INR


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--key-tenant", required=True)
    parser.add_argument("--only", choices=["real", "synthetic"], default=None)
    parser.add_argument("--out", default=None)
    parser.add_argument("--real-handover-line", default="",
                        help="handover line to test the real tenant with (not saved anywhere)")
    parser.add_argument("--real-description-file", default=None,
                        help="test the real tenant with this description instead of its saved one")
    parser.add_argument("--master-file", default=None,
                        help="use this master prompt text instead of the live one (test before publishing)")
    parser.add_argument("--situations-file", default=None,
                        help="JSONL of {business, when, do}: Situations cards for the real cases")
    parser.add_argument("--situations-business", default="astro",
                        help="which business's cards in --situations-file the real tenant gets")
    parser.add_argument("--real-file", default=None,
                        help="real cases from this file instead of golden_real.json (e.g. golden_kelirsm.json)")
    parser.add_argument("--ids", default=None, help="comma-separated case ids: run only these (a cheap recheck)")
    parser.add_argument("--max-rupees", type=float, default=100.0, help="refuse to run above this estimate")
    parser.add_argument("--estimate-only", action="store_true", help="print the cost estimate and stop")
    args = parser.parse_args()
    if args.situations_file:
        rows = [json.loads(line) for line in Path(args.situations_file).read_text().splitlines() if line.strip()]
        SITUATION_CARDS.extend(r for r in rows if r.get("business") == args.situations_business)
        print(f"Situations on: {len(SITUATION_CARDS)} cards for '{args.situations_business}'")
    if args.real_file:
        global REAL_FILE
        REAL_FILE = Path(args.real_file)
    if args.real_handover_line:
        global REAL_HANDOVER_LINE
        REAL_HANDOVER_LINE = args.real_handover_line
    if args.real_description_file:
        global REAL_DESCRIPTION
        REAL_DESCRIPTION = Path(args.real_description_file).read_text()
    if args.master_file:
        master = Path(args.master_file).read_text()
        ai_reply.get_master_prompt = lambda: master
    cases, businesses = load_cases(args.only)
    if args.ids:
        wanted = set(args.ids.split(","))
        cases = [c for c in cases if c["id"] in wanted]
    sem = asyncio.Semaphore(CONCURRENCY)
    rupees = await estimate(cases, businesses, args.key_tenant, sem)
    if args.estimate_only:
        return
    if rupees > args.max_rupees:
        print(f"Not run: the estimate is above Rs {args.max_rupees:.0f} (--max-rupees).")
        return
    results = await asyncio.gather(*(run_case(c, businesses, args.key_tenant, sem) for c in cases))
    summary = report(results)
    if args.out:
        Path(args.out).write_text(json.dumps({"summary": summary, "results": results},
                                             ensure_ascii=False, indent=1))


if __name__ == "__main__":
    from app.services import token_meter
    token_meter.mark_process_as_testing()   # AI Spend: this run's spend is Testing, not the client's
    asyncio.run(main())
