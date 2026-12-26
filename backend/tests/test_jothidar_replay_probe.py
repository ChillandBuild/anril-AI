"""The two-customer probe, offline: a throwaway Postgres holds the chats and a fake Google answers. No live call."""
import json
import stat
from datetime import timedelta

import httpx
import psycopg
import pytest

from app.companion import jothidar_replay_probe as probe
from app.companion.config_catalog import FIXED_EMBEDDING_MODEL
from app.companion.jothidar_replay import JothidarReplay, SimulatedReceipt
from app.companion.jothidar_replay_export import control_revision, open_source, read_inventory, read_snapshot
from app.companion.jothidar_replay_inventory import CUTOFF, ReplayScope
from app.companion.jothidar_replay_journal import ReplayJournal
from app.companion.jothidar_replay_source import SourceSnapshotError
from app.companion.memory_lab_v2 import ReleaseBDiagnosticStore
from app.companion.memory_v3 import memory_rules
from app.companion.keys import PROFILE_SEP
from app.companion.release_b_engines.contract import ProviderCallBlocked
from app.companion.release_b_engines.mem0_engine import Mem0ReleaseBEngine
from tests.release_b_pg_support import DRAFT_DIR

TENANT, AGENT = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
OTHER_AGENT = "33333333-3333-3333-3333-333333333333"
SCOPE = ReplayScope(TENANT, AGENT)
KEY = "synthetic-gemini-key-not-real-000"
CONTENT_KEY = "synthetic-stable-journal-content-key"
OPENROUTER_KEY = "synthetic-openrouter-key-not-real"
WRITER_MODEL, LUNA = probe.FLASH_LITE, probe.LUNA
SAID, REPLY = "I like jasmine tea", "PRIVATE-REPLY-TEXT"
TABLES = """
CREATE TABLE public.companions (id uuid PRIMARY KEY, tenant_id uuid, timezone text, memory_level int);
CREATE TABLE public.companion_end_users (id uuid PRIMARY KEY, tenant_id uuid, external_user_id text, timezone text,
  forgotten_at timestamptz, chat_read_after timestamptz);
CREATE TABLE public.companion_conversations (id uuid PRIMARY KEY, tenant_id uuid, companion_id uuid, end_user_id uuid,
  message_count int);
CREATE TABLE public.companion_messages (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid,
  companion_id uuid, conversation_id uuid, end_user_id uuid, role text, content text, created_at timestamptz);
"""


def _person(number):
    return f"aaaaaaaa-0000-0000-0000-{number:012d}"


def _chat(number, agent=AGENT):
    return f"{'bbbbbbbb' if agent == AGENT else 'cccccccc'}-0000-0000-0000-{number:012d}"


def add_chat(db, number, exchanges, *, account=None, start=CUTOFF, zone="Asia/Calcutta", agent=AGENT):
    db.execute("INSERT INTO companion_end_users VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
               (_person(number), TENANT, account or f"28{number:04d}", zone))
    db.execute("INSERT INTO companion_conversations VALUES (%s,%s,%s,%s,%s)",
               (_chat(number, agent), TENANT, agent, _person(number), exchanges * 2))
    for index in range(exchanges):
        for offset, (role, text) in enumerate((("user", f"{SAID} {number}-{index}"), ("assistant", REPLY))):
            db.execute(
                "INSERT INTO companion_messages (tenant_id, companion_id, conversation_id, end_user_id, role, content, "
                "created_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (TENANT, agent, _chat(number, agent), _person(number), role, text,
                 start + timedelta(minutes=index, seconds=offset)))


@pytest.fixture
def chats(pg_cluster):
    """The live chat tables' shape, in a throwaway database: (connection string, connection that may write)."""
    name = pg_cluster.new_database()
    dsn = pg_cluster.dsn(name)
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(TABLES)
        db.execute("INSERT INTO companions VALUES (%s,%s,'Asia/Kolkata',2), (%s,%s,'Asia/Kolkata',2)",
                   (AGENT, TENANT, OTHER_AGENT, TENANT))
        for number, exchanges in ((1, 14), (2, 9), (3, 8), (4, 7), (5, 6), (6, 1)):
            add_chat(db, number, exchanges)
        yield dsn, db
    pg_cluster.drop(name)


@pytest.fixture
def rehearsal(pg_cluster, pg_target):
    pg_cluster.apply(pg_cluster.databases[-1], DRAFT_DIR / "DRAFT_jothidar_replay.sql")
    return pg_target


class Google:
    """Answers like Google's API: the shapes of generateContent and embedContent, with token counts."""

    def __init__(self, *, writer=None, embedding=None):
        self.requests, self.writer, self.embedding = [], writer, embedding
        self.transport = httpx.MockTransport(self)

    def __call__(self, request):
        self.requests.append(request)
        writing = request.url.path.endswith(":generateContent")
        special = self.writer if writing else self.embedding
        if special is not None:
            return special(request)
        return httpx.Response(200, json=writer_body() if writing else embedding_body())


def writer_body(**changes):
    return {"modelVersion": "gemini-3.5-flash-lite", "candidates": [{"finishReason": "STOP", "content": {"parts": [
        {"text": json.dumps({"memory": [{"text": "likes jasmine tea"}]})}]}}],
        "usageMetadata": {"promptTokenCount": 8000, "candidatesTokenCount": 60, "thoughtsTokenCount": 40}, **changes}


def embedding_body(**changes):
    return {"embedding": {"values": [1.0] + [0.0] * 767}, "usageMetadata": {"promptTokenCount": 20}, **changes}


def transport(google, exposure=lambda: 0, **options):
    return probe.paid_transport(KEY, exposure=exposure, httpx_transport=google.transport, **options)


WRITE = ("writer", WRITER_MODEL, ([{"role": "system", "content": "Extract."}, {"role": "user", "content": SAID}], 1000, True))
EMBED = ("embedding", FIXED_EMBEDDING_MODEL, (SAID, "document"))


# ---- reading the chats --------------------------------------------------------------------------------------------
def test_the_reader_cannot_write_and_takes_only_the_text_it_needs(chats):
    dsn, db = chats
    add_chat(db, 7, 1, start=CUTOFF - timedelta(days=3))
    add_chat(db, 1, 3, agent=OTHER_AGENT)
    with open_source(dsn) as source:
        snapshot = read_snapshot(source, SCOPE)
        inventory = read_inventory(source, SCOPE)
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            source.execute("DELETE FROM companion_messages")
        source.rollback()
    text = json.dumps(snapshot)
    assert REPLY not in text and f"{SAID} 7-0" not in text and f"{SAID} 6-0" in text
    assert len(inventory.items) == 45                     # none of the other character's three
    assert inventory.reason_counts == {"eligible": 45, "before_cutoff": 1}
    assert {item.exchange.timezone_name for item in inventory.items} == {"Asia/Kolkata"}


def test_the_same_moment_reads_the_same_exchanges_while_customers_keep_chatting(chats):
    dsn, db = chats
    with open_source(dsn) as source:
        first = read_inventory(source, SCOPE)
        db.execute("INSERT INTO companion_messages (tenant_id, companion_id, conversation_id, end_user_id, role, "
                   "content, created_at) VALUES (%s,%s,%s,%s,'user','later',clock_timestamp())",
                   (TENANT, AGENT, _chat(3), _person(3)))
        db.execute("UPDATE companion_conversations SET message_count = message_count + 1 WHERE id = %s", (_chat(3),))
        again = read_inventory(source, SCOPE, first.through)
        assert again == first
        assert control_revision(source, SCOPE, first.through) == first.control_revision


@pytest.mark.parametrize("change", [
    "UPDATE companion_end_users SET forgotten_at = now() WHERE external_user_id = '280003'",
    "UPDATE companion_end_users SET chat_read_after = now() WHERE external_user_id = '280003'",
    "DELETE FROM companion_messages WHERE end_user_id = 'aaaaaaaa-0000-0000-0000-000000000003'",
    "UPDATE companions SET memory_level = 0",
])
def test_forgetting_deleting_or_switching_memory_off_changes_the_revision(chats, change):
    dsn, db = chats
    with open_source(dsn) as source:
        inventory = read_inventory(source, SCOPE)
        db.execute(change)
        assert control_revision(source, SCOPE, inventory.through) != inventory.control_revision


def test_memory_off_unknown_character_and_a_future_moment_are_refused(chats):
    dsn, db = chats
    with open_source(dsn) as source:
        with pytest.raises(SourceSnapshotError, match="source_character_not_found"):
            read_snapshot(source, ReplayScope(TENANT, _person(1)))
        with pytest.raises(SourceSnapshotError, match="invalid_snapshot_moment"):
            read_snapshot(source, SCOPE, CUTOFF + timedelta(days=36500))
        for level in (0, 1, None):                          # 1 is what the app itself saves for "off"
            db.execute("UPDATE companions SET memory_level = %s", (level,))
            with pytest.raises(SourceSnapshotError, match="memory_is_off"):
                read_snapshot(source, SCOPE)


# ---- what a call costs, and what happens when an answer goes wrong ------------------------------------------------
def test_the_price_counts_thinking_as_output_and_rounds_up():
    receipt = transport(Google()).respond(*WRITE)
    # 8,000 x 0.029 + (60 + 40) x 0.2418 rupees per 1,000 tokens
    assert receipt.actual_microinr == 232_000 + 24_180
    assert receipt.output.model_id == WRITER_MODEL and "jasmine" in receipt.output.text
    assert (receipt.output.input_tokens, receipt.output.output_tokens) == (8000, 100)
    embedded = transport(Google()).respond(*EMBED)
    assert embedded.actual_microinr == 386 and len(embedded.output) == 768
    assert probe.price_microinr(FIXED_EMBEDDING_MODEL, 1, 0) == 20


def test_the_reservation_is_above_any_answer_the_request_can_get():
    google = Google()
    calls = transport(google)
    bound = calls.estimate(*WRITE)
    calls.respond(*WRITE)
    sent = google.requests[0]
    assert bound >= probe.price_microinr(WRITER_MODEL, len(SAID.encode()), 1000)
    assert json.loads(sent.content)["generationConfig"]["maxOutputTokens"] == 1000
    assert sent.headers["x-goog-api-key"] == KEY and KEY not in str(sent.url)
    assert sent.url.host == "generativelanguage.googleapis.com"


@pytest.mark.parametrize("answer", [
    lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow")),
    lambda request: (_ for _ in ()).throw(httpx.ConnectError("gone")),
    lambda request: httpx.Response(200, text="not json"),
    lambda request: httpx.Response(500, json={"error": {"code": 500}}),
    lambda request: httpx.Response(302, headers={"location": "https://example.com"}),
    lambda request: httpx.Response(200, json=writer_body(usageMetadata=None)),
    lambda request: httpx.Response(200, json=writer_body(usageMetadata={"promptTokenCount": 8000})),
    lambda request: httpx.Response(200, json=writer_body(modelVersion="gemini-9-ultra")),
    lambda request: httpx.Response(200, json=writer_body(error={"code": 13})),
    lambda request: httpx.Response(200, json=writer_body(candidates=[])),
])
def test_an_answer_without_a_certain_price_gives_no_receipt_and_is_not_sent_again(answer):
    google = Google(writer=answer)
    assert transport(google).respond(*WRITE) is None
    assert len(google.requests) == 1


def test_a_refused_request_costs_nothing():
    refused = transport(Google(writer=lambda r: httpx.Response(429, json={"error": {"code": 429}}))).respond(*WRITE)
    assert isinstance(refused, SimulatedReceipt) and refused.actual_microinr == 0 and refused.output is None


def test_the_probe_limit_counts_everything_already_in_the_ledger_and_other_models_are_refused():
    google = Google()
    assert transport(google, exposure=lambda: 5_000_000).estimate(*WRITE) > 0
    with pytest.raises(ProviderCallBlocked, match="replay_budget_exhausted"):
        transport(google, exposure=lambda: 5_999_999).estimate(*WRITE)
    with pytest.raises(ProviderCallBlocked, match="replay_price_unavailable"):
        transport(google).estimate("writer", "google/gemini-3.8-flash", WRITE[2])
    with pytest.raises(ValueError):
        probe.paid_transport("", exposure=lambda: 0)
    assert not google.requests


# ---- Luna writes through OpenRouter, embeddings stay on Google ------------------------------------------------------
def luna_body(**changes):
    return {"model": LUNA, "provider": "OpenAI", "choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"memory": [{"text": "likes jasmine tea"}]})}}],
        "usage": {"prompt_tokens": 8000, "completion_tokens": 100, "cost": 0.0005, "is_byok": False}, **changes}


class Providers(Google):
    """Google for the embeddings, OpenRouter for Luna."""

    def __init__(self, luna=lambda request: httpx.Response(200, json=luna_body())):
        super().__init__()
        self.luna = luna

    def __call__(self, request):
        if request.url.host == "openrouter.ai":
            self.requests.append(request)
            return self.luna(request)
        return super().__call__(request)


LUNA_WRITE = ("writer", LUNA, WRITE[2])


def test_luna_is_sent_as_customers_chats_would_be_and_charged_what_openrouter_says():
    both = Providers()
    calls = transport(both, openrouter_key=OPENROUTER_KEY)
    bound = calls.estimate(*LUNA_WRITE)
    receipt = calls.respond(*LUNA_WRITE)
    sent, body = both.requests[0], json.loads(both.requests[0].content)
    assert (sent.url.host, sent.headers["authorization"]) == ("openrouter.ai", f"Bearer {OPENROUTER_KEY}")
    assert body["reasoning"] == {"effort": "minimal", "exclude": True} and body["max_tokens"] == 1000
    assert body["service_tier"] == "default" and body["provider"]["allow_fallbacks"] is False
    assert receipt.actual_microinr == 50_000 and receipt.model_id == LUNA      # 0.0005 dollars at 100 rupees
    assert (receipt.output.input_tokens, receipt.output.output_tokens) == (8000, 100)
    # The most it can cost: every byte a token at the dearest rate, and the whole output limit, thinking included.
    assert bound >= len(sent.content) * 125 // 10 + 1000 * 50
    calls.respond(*EMBED)
    assert both.requests[1].url.host == "generativelanguage.googleapis.com"


@pytest.mark.parametrize("usage", [
    {"prompt_tokens": 8000, "completion_tokens": 100},
    {"prompt_tokens": 8000, "completion_tokens": 100, "cost": 0, "is_byok": False},
    {"prompt_tokens": 8000, "completion_tokens": 100, "cost": 0.00001, "is_byok": True},     # only OpenRouter's fee
])
def test_luna_without_a_full_stated_charge_is_counted_at_the_dearest_list_price(usage):
    calls = transport(Providers(lambda r: httpx.Response(200, json=luna_body(usage=usage))), openrouter_key=OPENROUTER_KEY)
    assert calls.respond(*LUNA_WRITE).actual_microinr == 8000 * 125 // 10 + 100 * 50


@pytest.mark.parametrize("answer", [
    lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow")),
    lambda request: httpx.Response(502, json={"error": {"code": 502}}),
    lambda request: httpx.Response(200, json=luna_body(usage=None)),
    lambda request: httpx.Response(200, json=luna_body(model="openai/another")),
    lambda request: httpx.Response(200, json=luna_body(error={"code": 13})),
])
def test_an_unclear_luna_answer_keeps_its_reservation_and_is_not_sent_again(answer):
    both = Providers(answer)
    assert transport(both, openrouter_key=OPENROUTER_KEY).respond(*LUNA_WRITE) is None
    assert len(both.requests) == 1


def test_luna_needs_its_own_key():
    both = Providers()
    with pytest.raises(ProviderCallBlocked, match="replay_openrouter_key_missing"):
        transport(both).estimate(*LUNA_WRITE)
    assert not both.requests


# ---- the command ---------------------------------------------------------------------------------------------------
@pytest.fixture
def command(chats, rehearsal, monkeypatch, capsys):
    for name, value in (("source", chats[0]), ("target", rehearsal.dsn), ("content_key", CONTENT_KEY),
                        ("gemini_key", KEY), ("openrouter_key", OPENROUTER_KEY)):
        monkeypatch.setenv(probe._ENV[name], value)

    def call(name, google, *options, writer=WRITER_MODEL, already_spent=0):
        spent = ("--already-spent-microinr", str(already_spent)) if name == "run" and already_spent is not None else ()
        code = probe.main([name, "--tenant-id", TENANT, "--agent-id", AGENT, "--writer", writer, *spent,
                           *map(str, options)],
                          httpx_transport=google.transport)
        out = capsys.readouterr()
        assert KEY not in out.out + out.err and OPENROUTER_KEY not in out.out + out.err and SAID not in out.out + out.err
        return code, json.loads(out.out)

    return call


def test_the_plan_picks_two_customers_within_fifteen_exchanges_and_calls_nobody(command, rehearsal):
    google = Google()
    code, plan = command("plan", google)
    assert code == 0 and not google.requests
    assert (plan["customers"], plan["exchanges"], plan["writer_calls"], plan["embedding_calls_about"]) == (2, 15, 15, 45)
    assert plan["expected_cost_inr"] == pytest.approx(3.8831) and plan["most_it_can_spend_inr"] == 6
    assert plan["hard_cap_inr"] == 50
    assert command("plan", google, "--through", plan["through"])[1]["plan_id"] == plan["plan_id"]


def test_nothing_is_sent_without_the_approved_plan_and_a_new_review_sheet(command, tmp_path):
    google, sheet = Google(), tmp_path / "review.json"
    plan = command("plan", google)[1]
    moment = ("--through", plan["through"], "--review-sheet", sheet)
    assert command("run", google, *moment) == (2, {"error": "plan_not_approved"})
    assert command("run", google, *moment, "--approved-plan", "0" * 16) == (2, {"error": "plan_not_approved"})
    assert command("run", google, "--approved-plan", plan["plan_id"]) == (2, {"error": "through_is_required"})
    sheet.write_text("keep me")
    refused = command("run", google, *moment, "--approved-plan", plan["plan_id"])
    assert refused == (2, {"error": "review_sheet_must_be_a_new_file"})
    assert sheet.read_text() == "keep me" and not google.requests


def test_a_luna_run_has_its_own_plan_and_counts_earlier_spending(command, tmp_path):
    both = Providers()
    plan, other = command("plan", both, writer=LUNA)[1], command("plan", both)[1]
    assert plan["writer"] == LUNA and plan["plan_id"] != other["plan_id"]
    assert plan["expected_cost_inr"] < other["expected_cost_inr"]
    approved = ("--through", plan["through"], "--approved-plan", plan["plan_id"], "--review-sheet")
    assert command("run", both, *approved, tmp_path / "no.json") == (2, {"error": "plan_not_approved"})     # Flash Lite's run
    assert command("run", both, *approved, tmp_path / "no.json", writer=LUNA, already_spent=None) == (
        2, {"error": "already_spent_is_required"})
    assert command("plan", both, writer="google/gemini-3.8-flash") == (2, {"error": "replay_price_unavailable"})
    assert not both.requests


def test_a_luna_run_reports_its_own_cost_apart_from_what_was_carried(command, tmp_path):
    both, earlier = Providers(), 4_144_815
    plan = command("plan", both, writer=LUNA)[1]
    code, result = command("run", both, "--through", plan["through"], "--approved-plan", plan["plan_id"],
                           "--review-sheet", tmp_path / "luna.json", writer=LUNA, already_spent=earlier)
    assert code == 0 and result["checkpoints"] == {"done": 15}
    assert result["carried"] == earlier and result["exposure"] == earlier + result["charged"]
    assert result["full_reread_projected_inr"] == round(result["charged"] * 45 // 15 / 1_000_000, 4)
    assert {r.url.host for r in both.requests} == {"openrouter.ai", "generativelanguage.googleapis.com"}


def test_a_full_probe_run_review_and_rerun(command, tmp_path):
    google, sheet = Google(), tmp_path / "review.json"
    plan = command("plan", google)[1]
    approved = ("--through", plan["through"], "--approved-plan", plan["plan_id"], "--review-sheet")
    code, result = command("run", google, *approved, sheet)
    assert code == 0 and result["processed_exchanges"] == 15 and result["writer_calls"] == 15
    assert result["unresolved"] == 0 and result["charged"] == result["exposure"] <= probe.PROBE_CAP_MICROINR
    assert result["full_reread_projected_inr"] == pytest.approx(result["actual_cost_inr"] * 3, abs=0.001)
    assert result["full_reread_fits_hard_cap"] and result["accuracy"] == "pending_review"
    assert stat.S_IMODE(sheet.stat().st_mode) == 0o600

    sent = len(google.requests)
    again = command("run", google, *approved, tmp_path / "second.json")[1]
    assert again["processed_exchanges"] == 0 and again["charged"] == result["charged"]
    assert len(google.requests) == sent                    # nothing is bought twice

    assert command("score", google, *approved, sheet)[0] == 2            # not filled in yet
    content = json.loads(sheet.read_text())
    assert sorted(len(person["messages"]) for person in content["people"]) == [7, 8]
    for person in content["people"]:
        person["missed_facts"] = 0
        assert person["memories"]
        for memory in person["memories"]:
            memory["verdict"] = "supported"
    sheet.write_text(json.dumps(content))
    code, score = command("score", google, *approved, sheet)
    assert code == 0 and score["snapshot_passed"] and score["reviewed_exchanges"] == 15
    content["people"][0]["memories"][0]["verdict"] = "wrong"
    sheet.write_text(json.dumps(content))
    assert not command("score", google, *approved, sheet)[1]["snapshot_passed"]
    assert len(google.requests) == sent


def _lab_lines(target):
    store = ReleaseBDiagnosticStore(target)
    try:
        return store.list_records(tenant_id=TENANT, source="staging_replay", limit=100)
    finally:
        store.close()


def test_memory_lab_shows_each_replayed_exchange_without_chat_text(command, rehearsal, tmp_path):
    google = Google()
    plan = command("plan", google)[1]
    approved = ("--through", plan["through"], "--approved-plan", plan["plan_id"], "--review-sheet")
    assert command("run", google, *approved, tmp_path / "one.json")[1]["memory_lab_lines"] == 15
    lines = _lab_lines(rehearsal)
    assert len(lines) == 15 and {line.ledger_status for line in lines} == {"settled"}
    outcomes = [row["outcome"] for row in ReplayJournal(rehearsal, SCOPE, content_key=CONTENT_KEY.encode()).exchange_states()]
    stored = [line.stage_verdicts["storage"].verdict for line in lines]
    assert stored.count("pass") == outcomes.count("stored") > 0          # a repeated fact saves nothing new
    assert stored.count("not_evaluated") == outcomes.count("nothing_to_store")
    assert {line.stage_verdicts["final_answer"].verdict for line in lines} == {"not_evaluated"}
    written = json.dumps([line.to_dict() for line in lines])
    assert SAID not in written and REPLY not in written and KEY not in written
    command("run", google, *approved, tmp_path / "two.json")
    assert len(_lab_lines(rehearsal)) == 15                # the same state is not written twice


def test_memory_lab_shows_an_exchange_whose_charge_is_unknown_as_unresolved(command, rehearsal, tmp_path):
    def lost(request):
        raise httpx.ReadTimeout("slow")

    google = Google(writer=lost)
    plan = command("plan", google)[1]
    command("run", google, "--through", plan["through"], "--approved-plan", plan["plan_id"],
            "--review-sheet", tmp_path / "one.json")
    (line,) = _lab_lines(rehearsal)
    assert line.ledger_status == "unresolved" and not line.operation_completed
    assert line.stage_verdicts["storage"].verdict == "inconclusive"


def test_a_lost_answer_stops_the_run_and_blocks_the_next_one(command, tmp_path):
    def lost(request):
        raise httpx.ReadTimeout("slow")

    google = Google(writer=lost)
    plan = command("plan", google)[1]
    approved = ("--through", plan["through"], "--approved-plan", plan["plan_id"], "--review-sheet")
    result = command("run", google, *approved, tmp_path / "one.json")[1]
    writers = [r for r in google.requests if r.url.path.endswith(":generateContent")]
    assert len(writers) == 1 and result["unresolved"] == 1
    assert result["processed_exchanges"] == 0 and result["exposure"] > result["charged"]
    sent = len(google.requests)
    assert command("run", Google(), *approved, tmp_path / "two.json")[0] == 2
    assert len(google.requests) == sent


def test_the_probe_stops_at_its_own_limit(command, tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "PROBE_CAP_MICROINR", 2_000_000)
    monkeypatch.setattr(probe.paid_transport, "__kwdefaults__",
                        {**probe.paid_transport.__kwdefaults__, "cap_microinr": 2_000_000})
    google = Google()
    plan = command("plan", google)[1]
    result = command("run", google, "--through", plan["through"], "--approved-plan", plan["plan_id"],
                     "--review-sheet", tmp_path / "one.json")[1]
    assert result["dispatch_budget_exhausted"] and 0 < result["processed_exchanges"] < 15
    assert result["exposure"] <= 2_000_000 and result["unresolved"] == 0


def test_a_customer_who_deletes_their_chat_mid_run_stops_it(chats, rehearsal):
    dsn, db = chats
    google = Google()

    def forget_after_first(request):
        db.execute("UPDATE companion_end_users SET chat_read_after = now() WHERE external_user_id = '280003'")
        return httpx.Response(200, json=writer_body())

    google.writer = forget_after_first
    with open_source(dsn) as source:
        inventory = read_inventory(source, SCOPE)
        journal = ReplayJournal(rehearsal, SCOPE, content_key=CONTENT_KEY.encode())
        replay = JothidarReplay(journal, transport(google, lambda: journal.report()["exposure"]),
                               writer_model_id=WRITER_MODEL)
        try:
            chosen = probe.choose_people(inventory)
            revision = lambda: control_revision(source, SCOPE, inventory.through)
            result = probe.run(replay, inventory, chosen, revision)
            assert result["stopped"] == "exchange_requires_reconciliation" and result["processed_exchanges"] == 0
            assert all(not probe._records(replay, SCOPE, person) for person in {i.owner.user_id for i in chosen.items})
            with pytest.raises(ProviderCallBlocked, match="replay_source_controls_changed"):
                probe.run(replay, inventory, chosen, revision)
        finally:
            replay.close()
    assert sum(r.url.path.endswith(":generateContent") for r in google.requests) == 1


def _approved(command, google):
    plan = command("plan", google)[1]
    return "--through", plan["through"], "--approved-plan", plan["plan_id"], "--review-sheet"


def _kept_text(target):
    """Everything still stored about people, straight from the tables, whatever the app would show."""
    with psycopg.connect(target.dsn) as db:
        db.execute("SELECT set_config('app.scope', 'system', false)")
        tables = [name for (name,) in db.execute(
            "SELECT format('%I.%I', table_schema, table_name) FROM information_schema.tables "
            "WHERE table_schema = 'release_b' AND table_type = 'BASE TABLE'")]
        return " ".join(row or "" for table in tables for (row,) in db.execute(f"SELECT t::text FROM {table} t"))


@pytest.mark.parametrize("last_call", [False, True])
def test_a_customer_who_deletes_mid_run_leaves_no_sheet_and_no_memory(command, chats, rehearsal, tmp_path,
                                                                       last_call, monkeypatch):
    google, sheet, calls = Google(), tmp_path / "review.json", []

    def delete_chats():
        chats[1].execute("UPDATE companion_end_users SET chat_read_after = now()")

    if last_call:       # after the last check before Mem0 saves
        original = Mem0ReleaseBEngine.save_exchanges

        def saved_then_deleted(self, *args, **kwargs):
            outcome = original(self, *args, **kwargs)
            delete_chats()
            return outcome

        monkeypatch.setattr(Mem0ReleaseBEngine, "save_exchanges", saved_then_deleted)
    else:
        def later(request):
            calls.append(request)
            if len(calls) == 3:
                delete_chats()
            return httpx.Response(200, json=writer_body())

        google.writer = later
    code, result = command("run", google, *_approved(command, google), sheet)
    assert not sheet.exists() and result["review_sheet"] == "not_written" and result["stopped"]
    assert result["withdrawn_customers_erased"] >= 1 and "actual_cost_inr" in result
    assert "jasmine" not in _kept_text(rehearsal)


def test_a_sheet_that_cannot_be_written_is_refused_before_any_spending(command, tmp_path):
    google = Google()
    answer = command("run", google, *_approved(command, google), tmp_path / "missing" / "review.json")
    assert answer == (2, {"error": "review_sheet_folder_not_found"}) and not google.requests


@pytest.mark.parametrize("broken", ["write_private", "show_in_memory_lab"])
def test_a_failure_after_the_paid_run_never_hides_what_it_cost(command, tmp_path, monkeypatch, broken):
    def fail(*_args):
        raise OSError("disk full") if broken == "write_private" else RuntimeError("lab is down")

    monkeypatch.setattr(probe, broken, fail)
    google = Google()
    code, result = command("run", google, *_approved(command, google), tmp_path / "review.json")
    assert result["processed_exchanges"] == 15 and result["actual_cost_inr"] > 0


def test_tokens_google_counts_only_in_the_total_are_charged_as_output():
    usage = {"promptTokenCount": 8000, "candidatesTokenCount": 60, "totalTokenCount": 9000}
    receipt = transport(Google(writer=lambda _r: httpx.Response(200, json=writer_body(usageMetadata=usage)))).respond(*WRITE)
    assert receipt.actual_microinr == probe.price_microinr(WRITER_MODEL, 8000, 1000)


def test_a_busy_answer_can_be_tried_again_and_a_lost_one_only_at_its_full_price(command, tmp_path):
    busy = Google(writer=lambda _r: httpx.Response(429, json={"error": {"message": "slow down"}}))
    approved = _approved(command, busy)
    assert command("run", busy, *approved, tmp_path / "1.json")[1]["stopped"]
    good = Google()
    assert command("run", good, *approved, tmp_path / "2.json")[0] == 2 and not good.requests
    assert command("retry", good, *approved[:-1])[0] == 0 and not good.requests

    def lost(request):
        raise httpx.ReadTimeout("slow")

    assert command("run", Google(writer=lost), *approved, tmp_path / "3.json")[1]["unresolved"] == 1
    assert command("retry", good, *approved[:-1]) == (2, {"error": "replay_unresolved_charge"})
    code, held = command("retry", good, *approved[:-1], "--count-lost-answers-as-paid")
    assert code == 0 and held["unresolved"] == 0 and held["charged"] > 0
    code, result = command("run", good, *approved, tmp_path / "4.json")
    # The lost answer still counts at its full price, so the probe's own limit now ends one exchange earlier.
    assert result["processed_exchanges"] == 14 and result["dispatch_budget_exhausted"]
    assert held["charged"] < result["charged"] <= probe.PROBE_CAP_MICROINR and result["unresolved"] == 0


def _moves_every_message():
    """A writer that says the person lives somewhere new each time, and labels it."""
    towns = iter(range(1, 100))

    def answer(_request):
        memory = [{"text": f"Lives in Town{next(towns)}", "attributed_to": "user", "slot": "home_city"}]
        return httpx.Response(200, json=writer_body(candidates=[{"finishReason": "STOP", "content": {"parts": [
            {"text": json.dumps({"memory": memory})}]}}]))
    return answer


def test_the_sheet_shows_the_writers_labels_and_what_was_replaced(command, tmp_path):
    google, sheet = Google(writer=_moves_every_message()), tmp_path / "review.json"
    assert command("run", google, *_approved(command, google), sheet)[0] == 0
    for person in json.loads(sheet.read_text())["people"]:
        (left,) = person["memories"]
        assert left["slot"] == "home_city" and left["said_at"] and left["names_as_untrue"] == 0
        assert len(person["replaced"]) == len(person["messages"]) - 1
        assert {gone["reason"] for gone in person["replaced"]} == {"superseded"}
        assert left["text"] not in [gone["text"] for gone in person["replaced"]]


def test_the_sheet_shows_a_nickname_the_writer_dropped(command, tmp_path, monkeypatch):
    monkeypatch.setattr(memory_rules, "lost_words", lambda said, saved: ["Machan"])
    google, sheet = Google(writer=_moves_every_message()), tmp_path / "review.json"
    assert command("run", google, *_approved(command, google), sheet)[0] == 0
    for person in json.loads(sheet.read_text())["people"]:
        assert [m["dropped_words"] for m in person["memories"]] == [["Machan"]]


def test_the_sheet_points_at_a_memory_that_talks_about_our_records(command, tmp_path, monkeypatch):
    monkeypatch.setattr(memory_rules, "talks_about_records", lambda text: text.startswith("Lives in Town"))
    google, sheet = Google(writer=_moves_every_message()), tmp_path / "review.json"
    assert command("run", google, *_approved(command, google), sheet)[0] == 0
    for person in json.loads(sheet.read_text())["people"]:
        assert [m["odd_wording"] for m in person["memories"]] == [True]


def test_a_customer_who_deletes_keeps_no_copy_of_a_replaced_memory(command, chats, rehearsal, tmp_path):
    google = Google(writer=_moves_every_message())
    approved = _approved(command, google)
    assert command("run", google, *approved, tmp_path / "1.json")[0] == 0
    assert "Lives in Town" in _kept_text(rehearsal)
    chats[1].execute("UPDATE companion_end_users SET chat_read_after = now()")
    command("score", google, *approved, tmp_path / "1.json")
    assert "Lives in Town" not in _kept_text(rehearsal)


def test_a_deletion_between_two_runs_is_honoured_before_the_plan_is_even_checked(command, chats, rehearsal, tmp_path):
    google = Google()
    approved = _approved(command, google)
    assert command("run", google, *approved, tmp_path / "1.json")[0] == 0
    assert "jasmine" in _kept_text(rehearsal)
    chats[1].execute("UPDATE companion_end_users SET chat_read_after = now()")
    sent = len(google.requests)
    assert command("score", google, *approved, tmp_path / "1.json")[0] == 2
    assert "jasmine" not in _kept_text(rehearsal) and len(google.requests) == sent


def test_an_older_moment_or_a_memory_switch_never_erases_paid_work(command, chats, rehearsal, tmp_path):
    google = Google()
    approved = _approved(command, google)
    assert command("run", google, *approved, tmp_path / "1.json")[0] == 0
    before = _kept_text(rehearsal).count("jasmine")
    older = (CUTOFF + timedelta(minutes=3)).isoformat()
    assert command("score", google, "--through", older, *approved[2:], tmp_path / "1.json")[0] == 2
    chats[1].execute("UPDATE companions SET memory_level = 1")
    refused = command("score", google, *approved, tmp_path / "1.json")
    assert refused == (2, {"error": "source_character_memory_is_off"})
    assert _kept_text(rehearsal).count("jasmine") == before > 0


def test_two_profiles_of_one_account_are_not_two_customers(chats):
    dsn, db = chats
    db.execute("UPDATE companion_end_users SET external_user_id = '280003' || %s || 'wife' WHERE external_user_id = '280004'",
               (PROFILE_SEP,))
    with open_source(dsn) as source:
        inventory = read_inventory(source, SCOPE)
        chosen = {item.owner.user_id for item in probe.choose_people(inventory).items}
    assert len(chosen) == 2 and chosen != {_person(3), _person(4)}      # the pair it would pick otherwise


def test_an_unexpected_crash_mid_run_still_reports_the_money(command, tmp_path, monkeypatch):
    original, saves = Mem0ReleaseBEngine.save_exchanges, []

    def crash_on_the_third(self, *args, **kwargs):
        saves.append(1)
        if len(saves) == 3:
            raise RuntimeError("PRIVATE detail")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Mem0ReleaseBEngine, "save_exchanges", crash_on_the_third)
    google = Google()
    code, result = command("run", google, *_approved(command, google), tmp_path / "review.json")
    assert code == 2 and result["stopped"] == "RuntimeError" and result["actual_cost_inr"] > 0
    assert result["review_sheet"] == "not_written" and not (tmp_path / "review.json").exists()


_FIRST = f"(SELECT id FROM companion_messages WHERE end_user_id = '{_person(3)}' AND role = 'user' ORDER BY created_at LIMIT 1)"


@pytest.mark.parametrize("change", [
    # what the app's "forget this" does: the message goes, the chat's counter stays
    f"DELETE FROM companion_messages WHERE id = {_FIRST}",
    f"UPDATE companion_messages SET content = 'I like' WHERE id = {_FIRST}",
    f"UPDATE companion_end_users SET forgotten_at = now() WHERE id = '{_person(3)}'; "
    f"UPDATE companion_conversations SET message_count = message_count + 1 WHERE id = '{_chat(6)}'",
    f"DELETE FROM companion_messages WHERE end_user_id = '{_person(3)}'; DELETE FROM companion_end_users "
    f"WHERE id = '{_person(3)}'; DELETE FROM companions WHERE id = '{AGENT}'",
], ids=["one_message_removed", "words_cut", "forgotten_beside_an_odd_chat", "person_and_character_gone"])
def test_a_withdrawal_is_honoured_even_when_the_chats_no_longer_add_up(command, chats, rehearsal, tmp_path, change):
    google, sheet = Google(), tmp_path / "1.json"
    approved = _approved(command, google)
    assert command("run", google, *approved, sheet)[0] == 0
    engine_owner = {person["person"] for person in json.loads(sheet.read_text())["people"]}
    assert engine_owner == {_person(3), _person(4)}
    chats[1].execute(change)
    sent = len(google.requests)
    code, answer = command("run", google, *approved, sheet)       # refused for its old sheet name, after erasing
    assert code == 2 and answer["withdrawn_customers_erased"] == 1 and answer["delete_old_review_sheets"] is True
    kept = _kept_text(rehearsal)
    assert "jasmine tea 3-" not in kept and "jasmine tea 4-" in kept and len(google.requests) == sent


def test_a_change_after_the_last_call_is_not_reported_as_success(command, chats, tmp_path, monkeypatch):
    finished = probe.run

    def then_someone_else_deletes(*args):
        result = finished(*args)
        chats[1].execute(f"UPDATE companion_end_users SET chat_read_after = now() WHERE id = '{_person(6)}'")
        return result

    monkeypatch.setattr(probe, "run", then_someone_else_deletes)
    google = Google()
    code, result = command("run", google, *_approved(command, google), tmp_path / "1.json")
    assert code == 2 and result["review_sheet"] == "not_written" and "stopped" not in result


def test_a_mistyped_content_key_erases_nothing(command, rehearsal, tmp_path, monkeypatch):
    google = Google()
    approved = _approved(command, google)
    assert command("run", google, *approved, tmp_path / "1.json")[0] == 0
    before = _kept_text(rehearsal).count("jasmine")
    monkeypatch.setenv(probe._ENV["content_key"], "another private text of thirty-two characters")
    code, answer = command("score", google, *approved, tmp_path / "1.json")
    assert code == 2 and answer == {"error": "content_key_does_not_match"}
    assert _kept_text(rehearsal).count("jasmine") == before > 0


def test_a_login_that_cannot_see_every_row_is_refused_not_believed(command, chats, rehearsal, tmp_path, monkeypatch):
    """To such a login a hidden message looks deleted, and everyone's paid memory would be erased."""
    google = Google()
    approved = _approved(command, google)
    assert command("run", google, *approved, tmp_path / "1.json")[0] == 0
    before = _kept_text(rehearsal).count("jasmine")
    dsn, db = chats
    db.execute("DROP ROLE IF EXISTS replay_half_blind")
    db.execute("CREATE ROLE replay_half_blind LOGIN")
    try:
        db.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO replay_half_blind")
        db.execute("ALTER TABLE companion_messages ENABLE ROW LEVEL SECURITY")      # as on the live database
        monkeypatch.setenv(probe._ENV["source"], psycopg.conninfo.make_conninfo(dsn, user="replay_half_blind"))
        code, answer = command("score", google, *approved, tmp_path / "1.json")
        assert (code, answer) == (2, {"error": "database_error", "kind": "InsufficientPrivilege"})
        assert _kept_text(rehearsal).count("jasmine") == before > 0
        assert command("plan", google)[0] == 2
    finally:
        db.execute("DROP OWNED BY replay_half_blind")
        db.execute("DROP ROLE replay_half_blind")
