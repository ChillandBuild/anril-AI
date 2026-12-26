"""The two-customer probe of the Jothidar chat re-read. It spends real money, so it does nothing without approval.

    python -m app.companion.jothidar_replay_probe plan --writer <model id>
        Reads the chats (read-only), picks two customers, prints the calls, the cost, a plan id and the moment the
        reading stopped ("through"). Calls no model.
    python -m app.companion.jothidar_replay_probe run --writer <model id> --already-spent-microinr <n> --through <that moment> --approved-plan <plan id>
        --review-sheet <new private file>
        Only after Prem's explicit yes to that plan id. Memory goes into the private local rehearsal database.
    python -m app.companion.jothidar_replay_probe score --writer <model id> --through <that moment> --approved-plan <plan id>
        --review-sheet <the filled-in file>
        Checks the finished review and prints the totals. Calls no model.

There is deliberately no command here for the full re-read: that needs its own approval after the probe's report.

Money rules
- Every call is reserved in the one lasting ledger (jothidar_replay_journal, hard cap 50 rupees) before it is sent,
  at its worst case: each request byte counted as a whole token, plus the full output limit.
- The probe also stops at its own lower limit, PROBE_CAP_MICROINR, counted over everything in that ledger.
- A new rehearsal database must be told what earlier ones spent (--already-spent-microinr); it counts against both caps.
- Google's charge is worked out from its own token counts. Thinking counts as output; no cache discount is assumed.
  OpenRouter states its own charge; without one, the dearest list price is used.
- Nothing is retried. A request a provider refuses (HTTP 4xx) costs nothing and stops the run. A server error, or a lost
  or unreadable answer, keeps its whole reservation held and stops the run until a person has checked the bill.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from decimal import ROUND_CEILING, Decimal
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg

from app.companion import release_b_pg
from app.companion.config_catalog import FIXED_EMBEDDING_DIMS, FIXED_EMBEDDING_MODEL
from app.companion.gateway.adapters import AdapterRequest, OpenRouterAdapter
from app.companion.gateway.transports import DirectGoogleHTTPTransport, OpenRouterHTTPTransport
from app.companion.jothidar_replay import (
    JothidarReplay, PersonReview, RehearsalTransport, SimulatedReceipt,
)
from app.companion.jothidar_replay_export import control_revision, messages_still_there, open_source, read_inventory
from app.companion.jothidar_replay_inventory import Inventory, ReplayScope, digest
from app.companion.jothidar_replay_lab import show_in_memory_lab
from app.companion.jothidar_replay_journal import CAP_MICROINR, ReplayJournal
from app.companion.jothidar_replay_source import SourceSnapshotError
from app.companion.memory_lab_v2 import ReleaseBDiagnosticStore
from app.companion.memory_v3 import memory_rules
from app.companion.release_b_engines.contract import (
    Owner, ProviderCallBlocked, ProviderCallUncertain, WriterReply,
)

PROBE_PEOPLE = 2
PROBE_EXCHANGES = 15
PROBE_CAP_MICROINR = 6_000_000
# Tenths of a micro-rupee per token (in, out): Operator Console -> AI Spend -> provider rates, read 25 Dec 2026
# (rupees per 1,000 tokens: 0.029 and 0.2418 for the writer, 0.0193 for the embedding).
# Luna: OpenRouter's dearest list price, 0.125 dollars in and 0.50 out per million tokens, at 100 rupees a dollar.
FLASH_LITE, LUNA = "google/gemini-3.5-flash-lite", "openai/gpt-6-luna"
MICROINR_PER_USD = 100_000_000
RATES = {FLASH_LITE: (290, 2418), LUNA: (125, 500), FIXED_EMBEDDING_MODEL: (193, 0)}
# Per message, for the forecast only. Flash Lite: average of the 25 Dec 2026 probes. Luna: about 7,700 tokens in and
# 260 out with nothing cached; the 25 Dec test really paid 23,000 because most of its input was cached.
TYPICAL_WRITER_MICROINR = {FLASH_LITE: 257_000, LUNA: 110_000}
TYPICAL_EMBEDDING_MICROINR = 625
EMBEDDINGS_PER_EXCHANGE = 3
_TASK = {"document": "RETRIEVAL_DOCUMENT", "query": "RETRIEVAL_QUERY"}
_ENV = {
    "source": "JOTHIDAR_REPLAY_SOURCE_DSN", "target": "JOTHIDAR_REPLAY_TARGET_DSN",
    "content_key": "JOTHIDAR_REPLAY_CONTENT_KEY", "gemini_key": "JOTHIDAR_REPLAY_GEMINI_KEY",
    "openrouter_key": "JOTHIDAR_REPLAY_OPENROUTER_KEY",
}


def price_microinr(model: str, tokens_in: int, tokens_out: int) -> int:
    rate_in, rate_out = RATES[model]
    return -(-(tokens_in * rate_in + tokens_out * rate_out) // 10)   # rounded up


def priced_writer(model: str) -> str:
    if model not in TYPICAL_WRITER_MICROINR:
        raise ProviderCallBlocked("replay_price_unavailable")
    return model


def _request(role: str, model: str, payload, key: str, openrouter_key: str = "") -> AdapterRequest:
    if role == "writer" and model in TYPICAL_WRITER_MICROINR:
        messages, max_output_tokens, json_mode = payload
        body = {"messages": messages, "max_tokens": int(max_output_tokens)}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if model == LUNA:      # built by the live connector, so the test sends exactly what customers' chats would
            return OpenRouterAdapter(route_id="openrouter_standard").build_request(
                model_id=model, role=role, payload=body, api_key=openrouter_key, expected_funding_source="anril_managed")
    elif role == "embedding" and model == FIXED_EMBEDDING_MODEL:
        text, kind = payload
        body = {"input": text, "taskType": _TASK[kind]}
    else:
        raise ProviderCallBlocked("replay_price_unavailable")
    return AdapterRequest(route_id="direct_google", provider="google", model_id=model, role=role,
                          expected_funding_source="tenant", body=body, api_key=key)


def _count(usage: dict, name: str) -> int | None:
    value = usage.get(name)
    return value if type(value) is int and value >= 0 else None


def _openrouter_receipt(model: str, answer) -> SimulatedReceipt | None:
    body = answer.payload or {}
    usage = body.get("usage") or {}
    tokens_in, written = _count(usage, "prompt_tokens"), _count(usage, "completion_tokens")
    if not tokens_in or written is None or body.get("error") is not None or body.get("model") != model:
        return None
    paid = price_microinr(model, tokens_in, written)      # completion_tokens already holds the thinking
    if usage.get("cost") and usage.get("is_byok") is False:
        paid = int((Decimal(str(usage["cost"])) * MICROINR_PER_USD).to_integral_value(ROUND_CEILING))
    reply = WriterReply(body.get("content") or "", model, tokens_in, written,
                        truncated=body.get("finish_reason") == "length")
    return SimulatedReceipt(uuid4(), model, paid, reply)


def paid_transport(api_key: str, *, exposure, openrouter_key: str = "", cap_microinr: int = PROBE_CAP_MICROINR,
                   httpx_transport: httpx.BaseTransport | None = None) -> RehearsalTransport:
    """The production Google and OpenRouter connectors behind the replay's estimate/respond pair.

    exposure() is the lasting ledger's spent-plus-held total, so a second run cannot start a fresh allowance."""
    if not api_key or len(api_key) < 20:
        raise ValueError("A Gemini key is required")
    google = DirectGoogleHTTPTransport(httpx_transport=httpx_transport)
    openrouter = OpenRouterHTTPTransport(httpx_transport=httpx_transport)

    def estimate(role, model, payload) -> int:
        if model == LUNA and len(openrouter_key) < 20:
            raise ProviderCallBlocked("replay_openrouter_key_missing")
        request = _request(role, model, payload, api_key, openrouter_key)
        _, wire = (openrouter if model == LUNA else google)._build_wire_body(request)
        limit = request.body.get("max_tokens", 0)
        bound = price_microinr(model, len(json.dumps(wire, ensure_ascii=False).encode()), limit)
        if exposure() + bound > cap_microinr:
            raise ProviderCallBlocked("replay_budget_exhausted")
        return bound

    def respond(role, model, payload) -> SimulatedReceipt | None:
        try:
            answer = (openrouter if model == LUNA else google)(_request(role, model, payload, api_key, openrouter_key))
        except Exception:
            return None      # sent, but no readable answer: it may have been billed, so the reservation stays held
        if 400 <= answer.http_status < 500:
            return SimulatedReceipt(uuid4(), model, 0, None)      # refused, which bills nothing
        if answer.http_status != 200:
            return None
        if model == LUNA:
            return _openrouter_receipt(model, answer)
        body = answer.payload or {}
        usage = body.get("usage") or {}
        tokens_in = _count(usage, "embedding_tokens" if role == "embedding" else "prompt_token_count")
        if not tokens_in or body.get("error") is not None or body.get("model") != model:
            return None      # no token count, or another model answered: the price is unknown
        if role == "embedding":
            return SimulatedReceipt(uuid4(), model, price_microinr(model, tokens_in, 0), body.get("embedding"))
        written = _count(usage, "candidates_token_count")
        thought = _count(usage, "thoughts_tokens") or 0
        total = _count(usage, "total_tokens")
        if written is None and (total is None or total < tokens_in + thought):
            return None
        if total is not None:      # tokens only the total mentions are output too, so they are never missed
            written = max(written or 0, total - tokens_in - thought)
        reply = WriterReply(body.get("content") or "", model, tokens_in, written + thought,
                            truncated=body.get("finish_reason") == "length")
        return SimulatedReceipt(uuid4(), model, price_microinr(model, tokens_in, written + thought), reply)

    return RehearsalTransport(estimate, respond)


def choose_people(inventory: Inventory) -> Inventory:
    """The two customers with the longest chats that fit in PROBE_EXCHANGES together. Same data, same choice."""
    chats: dict[str, list] = {}
    for item in inventory.items:
        chats.setdefault(item.owner.user_id, []).append(item)
    sizes = sorted(((len(items), person) for person, items in chats.items()), key=lambda entry: (-entry[0], entry[1]))
    best = None
    for index, (first, person) in enumerate(sizes):
        for second, other in sizes[index + 1:]:
            if first + second <= PROBE_EXCHANGES and inventory.accounts[person] != inventory.accounts[other]:
                if best is None or (second, first) > best[0]:
                    best = ((second, first), {person, other})
                break
    if best is None:
        raise SourceSnapshotError("no_two_customers_fit_the_probe")
    chosen = best[1]
    return replace(inventory, items=tuple(item for item in inventory.items if item.owner.user_id in chosen))


def plan_id(probe: Inventory, writer: str) -> str:
    return digest("jothidar-probe-v1", probe.scope.tenant_id, probe.scope.agent_id, probe.through.isoformat(),
                  PROBE_CAP_MICROINR, [writer, FIXED_EMBEDDING_MODEL], [item.source_id for item in probe.items])[:16]


def _typical(exchanges: int, writer: str) -> int:
    return exchanges * (TYPICAL_WRITER_MICROINR[writer] + EMBEDDINGS_PER_EXCHANGE * TYPICAL_EMBEDDING_MICROINR)


def _rupees(microinr: int) -> float:
    return round(microinr / 1_000_000, 4)


def plan(inventory: Inventory, writer: str) -> dict:
    probe = choose_people(inventory)
    count = len(probe.items)
    return {
        "plan_id": plan_id(probe, writer), "writer": writer, "through": inventory.through.isoformat(), "customers": PROBE_PEOPLE, "exchanges": count,
        "writer_calls": count, "embedding_calls_about": count * EMBEDDINGS_PER_EXCHANGE,
        "expected_cost_inr": _rupees(_typical(count, writer)), "most_it_can_spend_inr": _rupees(PROBE_CAP_MICROINR),
        "full_reread_forecast_inr": _rupees(_typical(len(inventory.items), writer)), "hard_cap_inr": _rupees(CAP_MICROINR),
        "inventory": inventory.report(),
    }


def _records(replay: JothidarReplay, scope: ReplayScope, person: str):
    return replay.engine.list_records(Owner(scope.tenant_id, scope.agent_id, person))


def review_sheet(replay: JothidarReplay, probe: Inventory) -> dict:
    """Each customer's own messages beside what was stored, for a person to mark. The writer's labels and the
    memories a newer one replaced are there too, so a wrong replacement can be seen, and so is any nickname the
    message used that its memories dropped, and a memory that talks about our records instead of the person."""
    people = []
    for person in sorted({item.owner.user_id for item in probe.items}):
        people.append({
            "person": person,
            "messages": [{"id": item.source_id, "said_on": item.exchange.said_on, "text": item.exchange.user_text}
                         for item in probe.items if item.owner.user_id == person],
            "memories": [{"id": record.record_id, "text": record.text, "verdict": None, "slot": record.slot,
                          "said_at": record.said_at, "names_as_untrue": len(record.replaces),
                          "dropped_words": list(record.lost_words),
                          "odd_wording": memory_rules.talks_about_records(record.text)}
                         for record in _records(replay, probe.scope, person)],
            "replaced": [{"text": gone["text"], "reason": gone["reason"]} for gone in replay.upkeep.archived(
                Owner(probe.scope.tenant_id, probe.scope.agent_id, person))],
            "missed_facts": None,
        })
    return {"verdicts": ["supported", "wrong", "made_up", "outdated"], "people": people}


def score(replay: JothidarReplay, probe: Inventory, active_revision, sheet: dict) -> dict:
    marked = {person["person"]: person for person in sheet["people"]}

    def review(owner, source, records) -> PersonReview:
        person = marked[owner.user_id]
        return PersonReview(frozenset(message["id"] for message in person["messages"]),
                            {memory["id"]: memory["verdict"] for memory in person["memories"]},
                            person["missed_facts"])

    return replay.audit(probe, active_revision=active_revision, review=review)


def run(replay: JothidarReplay, inventory: Inventory, probe: Inventory, active_revision) -> dict:
    result = replay.run(probe, active_revision=active_revision, max_exchanges=PROBE_EXCHANGES)
    done = result["checkpoints"].get("done", 0)
    forecast = (result["exposure"] - result["carried"]) * len(inventory.items) // done if done else None
    return {
        **{key: value for key, value in result.items() if key != "inventory"},
        "actual_cost_inr": _rupees(result["charged"]), "held_or_spent_inr": _rupees(result["exposure"]),
        "full_reread_projected_inr": None if forecast is None else _rupees(forecast),
        "full_reread_fits_hard_cap": None if forecast is None else forecast + result["carried"] <= CAP_MICROINR,
        "accuracy": "pending_review",
    }


def erase_withdrawn(replay: JothidarReplay, source, scope: ReplayScope) -> dict:
    """Anyone who deleted or trimmed a replayed message, or was forgotten, keeps nothing here either.

    → what to print: nothing, or how many people and a reminder, repeated every time, about sheets written before."""
    people = sorted({row["person_id"] for row in replay.journal.exchange_states()})
    gone = replay.journal.withdrawn_people(messages_still_there(source, scope, people)) if people else set()
    for person in sorted(gone):
        replay.engine.forget_all(Owner(scope.tenant_id, scope.agent_id, person))
        replay.upkeep.erase(scope.tenant_id, scope.agent_id, person)
    return {"withdrawn_customers_erased": len(gone), "delete_old_review_sheets": True} if gone else {}


def run_and_report(replay: JothidarReplay, inventory: Inventory, probe: Inventory, source, sheet: Path) -> dict:
    """The paid run, then everything that must happen after it. Nothing here may hide what the run cost."""
    scope, journal = inventory.scope, replay.journal

    def revision() -> str:
        return control_revision(source, scope, inventory.through)

    try:
        result = run(replay, inventory, probe, revision)
    except Exception as exc:
        spent = journal.report()
        result = {**spent, "stopped": _safe(exc), "actual_cost_inr": _rupees(spent["charged"]),
                  "held_or_spent_inr": _rupees(spent["exposure"])}
    result["review_sheet"] = "not_written"
    try:
        result.update(erase_withdrawn(replay, source, scope))
        if "stopped" not in result and revision() == inventory.control_revision:
            write_private(sheet, review_sheet(replay, probe))
            result["review_sheet"] = "written"
    except Exception as exc:
        result["after_run_error"] = type(exc).__name__
    result["memory_lab_lines"] = _show(journal, journal.target)
    return result


def retry(replay: JothidarReplay, probe: Inventory, *, lost_answers_are_paid: bool) -> dict:
    """Let a stopped exchange be tried again. Only when the last run has ended: it refuses if anything was stored, and
    a lost answer must first be counted at the most it could have cost."""
    journal = replay.journal
    stopped = [row["exchange_id"] for row in journal.exchange_states() if row["state"] in ("active", "interrupted")]
    items = [item for item in probe.items if item.source_id in stopped]
    if len(stopped) != 1 or len(items) != 1:
        raise ValueError("nothing_to_retry")
    journal.set_paused(True)
    try:
        if lost_answers_are_paid:
            journal.settle_unresolved_at_reservation(items[0].source_id, uuid4())
        replay.retry_verified_unchanged_target(items[0], uuid4())
    finally:
        journal.set_paused(False)
    return journal.report()


def write_private(path: Path, content: dict) -> None:
    """A new file only its owner can read. An existing file is never replaced."""
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        json.dump(content, out, ensure_ascii=False, indent=2)


def _setting(name: str) -> str:
    value = os.environ.get(_ENV[name], "")
    if not value:
        raise ValueError(f"{_ENV[name]} is not set")
    return value


def main(argv: list[str] | None = None, *, httpx_transport: httpx.BaseTransport | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("plan", "run", "retry", "score"))
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--agent-id", required=True)
    parser.add_argument("--writer", required=True)
    parser.add_argument("--already-spent-microinr", type=int)
    parser.add_argument("--through", type=datetime.fromisoformat)
    parser.add_argument("--approved-plan", default="")
    parser.add_argument("--review-sheet", type=Path)
    parser.add_argument("--count-lost-answers-as-paid", action="store_true")
    args = parser.parse_args(argv)
    withdrawn: dict = {}
    try:
        scope = ReplayScope(args.tenant_id, args.agent_id)
        writer = priced_writer(args.writer)
        with closing(open_source(_setting("source"))) as source:
            if args.command == "plan":
                print(json.dumps(plan(read_inventory(source, scope, args.through), writer), sort_keys=True))
                return 0
            if args.through is None:
                raise ValueError("through_is_required")
            if args.command == "run" and args.already_spent_microinr is None:
                raise ValueError("already_spent_is_required")
            target = release_b_pg.PgTarget(_setting("target"))
            journal = ReplayJournal(target, scope, content_key=_setting("content_key").encode(),
                                    carried_microinr=args.already_spent_microinr)
            transport = (paid_transport(_setting("gemini_key"), exposure=lambda: journal.report()["exposure"],
                                        openrouter_key=_setting("openrouter_key") if writer == LUNA else "",
                                        httpx_transport=httpx_transport)
                         if args.command == "run" else RehearsalTransport(_no_calls, _no_calls))
            with closing(JothidarReplay(journal, transport, writer_model_id=writer)) as replay:
                withdrawn = erase_withdrawn(replay, source, scope)      # before any check can refuse and leave it
                if args.command != "retry" and args.review_sheet is None or (
                        args.command == "run" and args.review_sheet.exists()):
                    raise ValueError("review_sheet_must_be_a_new_file")
                if args.command == "run" and not os.access(args.review_sheet.absolute().parent, os.W_OK):
                    raise ValueError("review_sheet_folder_not_found")
                inventory = read_inventory(source, scope, args.through)
                probe = choose_people(inventory)
                if args.approved_plan != plan_id(probe, writer):
                    raise ValueError("plan_not_approved")
                if args.command == "run":
                    result = run_and_report(replay, inventory, probe, source, args.review_sheet)
                elif args.command == "retry":
                    result = retry(replay, probe, lost_answers_are_paid=args.count_lost_answers_as_paid)
                else:
                    sheet = json.loads(args.review_sheet.read_text(encoding="utf-8"))
                    result = score(replay, probe, lambda: control_revision(source, scope, inventory.through), sheet)
    except psycopg.Error as exc:
        print(json.dumps({"error": "database_error", "kind": type(exc).__name__, **withdrawn}))      # never the address
        return 2
    except (ProviderCallBlocked, ProviderCallUncertain, ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({"error": _safe(exc), **withdrawn}))
        return 2
    print(json.dumps({**withdrawn, **result}, sort_keys=True))
    unfinished = "stopped" in result or "after_run_error" in result or result.get("review_sheet") == "not_written"
    return 2 if unfinished else 0


def _show(journal: ReplayJournal, target: release_b_pg.PgTarget) -> int | None:
    """Memory Lab only watches, so its failure must not hide the paid run's result. → None if it failed"""
    try:
        with closing(ReleaseBDiagnosticStore(target)) as lab:
            return show_in_memory_lab(journal, lab)
    except Exception:
        return None


def _no_calls(*_args):
    raise ProviderCallBlocked("scoring_calls_no_model")


def _safe(exc: Exception) -> str:
    """Our own fixed messages only; anything else could repeat private data."""
    text = str(exc)
    known = isinstance(exc, (ProviderCallBlocked, ProviderCallUncertain, SourceSnapshotError)) or type(exc) is ValueError
    return text[:200] if known and not isinstance(exc, json.JSONDecodeError) else type(exc).__name__


if __name__ == "__main__":
    raise SystemExit(main())
