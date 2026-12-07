"""Situations API (WHEN -> DO cards): create / edit / delete / restore with history, bulk paste,
and the two older ways a card gets in (Teach after a handover, Couldn't answer).
No network and no live database: a fake db, with embedding and the consistency check stubbed."""
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role
from app.main import app
from app.routes import ai_setup as setup_routes
from app.routes import ai_teach as teach_routes
from app.routes import chat_actions
from app.routes import situations as routes
from app.services import ai_teach, consistency
from app.services import situations as sit
from fake_supabase import FakeSupabase

T = "t1"
OTHER = "t2"


class Spy:
    """Stands in for embed_item and run_check_safely; records what was scheduled."""

    def __init__(self):
        self.embeds: list[tuple] = []
        self.checks: list[str] = []

    async def embed(self, tenant_id, item_id, when):
        self.embeds.append((tenant_id, item_id, when))

    async def check(self, tenant_id):
        self.checks.append(tenant_id)


@pytest.fixture
def env():
    ai_teach.clear_cache()
    db = FakeSupabase()
    spy = Spy()
    client = TestClient(app)
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}

    def as_role(role, permissions=(), tenant=T):
        app.dependency_overrides[get_tenant_and_role] = lambda: {
            "tenant_id": tenant, "role": role, "user_id": "u1", "caller_id": None, "permissions": list(permissions)}

    as_role("manager", ["knowledge.manage"])
    patches = [
        patch.object(mod, "get_supabase", return_value=db)
        for mod in (routes, teach_routes, chat_actions, setup_routes)
    ] + [
        patch.object(sit, "embed_item", spy.embed),
        patch.object(consistency, "run_check_safely", spy.check),
    ]
    for p in patches:
        p.start()
    yield type("Env", (), {"db": db, "spy": spy, "client": client, "as_role": staticmethod(as_role)})
    for p in patches:
        p.stop()
    app.dependency_overrides.clear()
    ai_teach.clear_cache()


def cards(db, tenant=T):
    return [r for r in db.rows("ai_teach_items") if r["tenant_id"] == tenant and r["kind"] == "answer"]


def make(env, when="Customer asks for the price", do="Say the team shares pricing on a call."):
    res = env.client.post("/api/v1/situations/", json={"when": when, "do": do})
    assert res.status_code == 200, res.text
    return res.json()


# ---------- permissions and limits ----------

def test_manager_can_create(env):
    card = make(env)
    assert card["when"] == "Customer asks for the price"
    assert card["do"] == "Say the team shares pricing on a call."
    assert card["id"] and card["source"] == "manual"
    row = cards(env.db)[0]
    assert (row["prompt"], row["reply"], row["tenant_id"]) == (card["when"], card["do"], T)
    version = env.db.rows("knowledge_versions")[0]
    assert (version["kind"], version["reason"], version["teach_item_id"], version["document_id"]) == (
        "situation", "edit", card["id"], None)
    assert version["content"] == f"WHEN: {card['when']}\nDO: {card['do']}"


def test_viewer_cannot_create(env):
    env.as_role("viewer", ["knowledge.view"])
    res = env.client.post("/api/v1/situations/", json={"when": "a b c", "do": "x"})
    assert res.status_code == 403
    assert cards(env.db) == []
    assert env.client.get("/api/v1/situations/").status_code == 200    # reading is allowed


def test_viewer_cannot_edit_delete_restore_or_parse(env):
    card = make(env)
    env.as_role("viewer", ["knowledge.view"])
    assert env.client.patch(f"/api/v1/situations/{card['id']}", json={"do": "x"}).status_code == 403
    assert env.client.delete(f"/api/v1/situations/{card['id']}").status_code == 403
    assert env.client.post("/api/v1/situations/versions/abc/restore").status_code == 403
    assert env.client.post("/api/v1/situations/parse", json={"text": "x"}).status_code == 403
    assert env.client.post("/api/v1/situations/bulk", json={"text": "x"}).status_code == 403


def test_do_801_chars_422(env):
    res = env.client.post("/api/v1/situations/", json={"when": "Customer asks", "do": "x" * 801})
    assert res.status_code == 422
    assert res.json()["detail"] == "DO is 801 characters; the most is 800."
    assert cards(env.db) == []
    assert env.client.post("/api/v1/situations/", json={"when": "Customer asks", "do": "x" * 800}).status_code == 200


def test_when_161_and_empty_copy(env):
    res = env.client.post("/api/v1/situations/", json={"when": "w" * 161, "do": "ok"})
    assert (res.status_code, res.json()["detail"]) == (422, "WHEN is 161 characters; the most is 160.")
    res = env.client.post("/api/v1/situations/", json={"when": "  ", "do": "ok"})
    assert (res.status_code, res.json()["detail"]) == (422, "Write the WHEN line first.")
    res = env.client.post("/api/v1/situations/", json={"when": "Customer asks", "do": " "})
    assert (res.status_code, res.json()["detail"]) == (422, "Write the DO line first.")


# ---------- list ----------

def test_list_newest_first_with_totals_and_embedding_flag(env):
    a = make(env, "First question", "First answer")
    b = make(env, "Second question", "Second answer")
    for row in env.db.rows("ai_teach_items"):
        row["updated_at"] = "2026-01-01T00:00:01" if row["id"] == a["id"] else "2026-01-01T00:00:09"
        if row["id"] == a["id"]:
            row["when_embedding"] = "[0.1]"
    body = env.client.get("/api/v1/situations/").json()
    assert [c["id"] for c in body["cards"]] == [b["id"], a["id"]]
    assert {c["id"]: c["has_embedding"] for c in body["cards"]} == {a["id"]: True, b["id"]: False}
    assert set(body["cards"][0]) >= {"id", "when", "do", "source", "business_line_id", "line_name", "updated_at"}
    assert "when_embedding" not in body["cards"][0]
    assert body["total_chars"] == sum(len(w) + len(d) + 12 for w, d in
                                      [("First question", "First answer"), ("Second question", "Second answer")])
    assert body["all_in"] is True


def test_list_all_in_false_when_over_budget(env):
    make(env, "Big one", "d" * 800)
    for i in range(3):
        make(env, f"Another question {i}", "d" * 800)
    body = env.client.get("/api/v1/situations/").json()
    assert body["total_chars"] > 2500 and body["all_in"] is False


def test_list_only_this_tenants_cards_and_words_excluded(env):
    make(env)
    env.db.add("ai_teach_items", tenant_id=OTHER, kind="answer", prompt="theirs", reply="no", match_key="theirs")
    ai_teach.save_item(env.db, T, "word", "pattu", "silk")
    body = env.client.get("/api/v1/situations/").json()
    assert [c["when"] for c in body["cards"]] == ["Customer asks for the price"]


# ---------- edit, delete, restore ----------

def test_patch_validates_only_sent_fields_and_saves_version(env):
    card = make(env)
    row = cards(env.db)[0]
    row["reply"] = "L" * 900                      # an old card from before the 800 limit
    res = env.client.patch(f"/api/v1/situations/{card['id']}", json={"when": "Customer asks the cost"})
    assert res.status_code == 200, res.text
    assert res.json()["when"] == "Customer asks the cost" and len(res.json()["do"]) == 900
    res = env.client.patch(f"/api/v1/situations/{card['id']}", json={"do": "y" * 801})
    assert (res.status_code, res.json()["detail"]) == (422, "DO is 801 characters; the most is 800.")
    res = env.client.patch(f"/api/v1/situations/{card['id']}", json={"do": "Short answer."})
    assert res.status_code == 200 and cards(env.db)[0]["reply"] == "Short answer."
    versions = [v for v in env.db.rows("knowledge_versions") if v["teach_item_id"] == card["id"]]
    assert versions[-1]["content"] == "WHEN: Customer asks the cost\nDO: Short answer."
    assert all(v["reason"] in ("edit", "baseline") for v in versions)


def test_patch_missing_card_404_and_words_are_not_cards(env):
    assert env.client.patch("/api/v1/situations/nope", json={"do": "x"}).status_code == 404
    word = ai_teach.save_item(env.db, T, "word", "pattu", "silk")
    assert env.client.patch(f"/api/v1/situations/{word['id']}", json={"do": "x"}).status_code == 404
    assert env.client.delete(f"/api/v1/situations/{word['id']}").status_code == 404
    assert env.db.rows("ai_teach_items")[0]["reply"] == "silk"


def test_delete_then_restore_recreates(env):
    card = make(env)
    res = env.client.delete(f"/api/v1/situations/{card['id']}")
    assert (res.status_code, res.json()) == (200, {"deleted": True})
    assert cards(env.db) == []
    versions = env.client.get(f"/api/v1/situations/versions?item_id={card['id']}").json()
    deleted = next(v for v in versions if v["reason"] == "delete")
    assert deleted["content"] == f"WHEN: {card['when']}\nDO: {card['do']}"
    res = env.client.post(f"/api/v1/situations/versions/{deleted['id']}/restore")
    assert res.status_code == 200, res.text
    back = res.json()
    assert (back["when"], back["do"]) == (card["when"], card["do"])
    assert len(cards(env.db)) == 1
    new_versions = [v for v in env.db.rows("knowledge_versions") if v["teach_item_id"] == back["id"]]
    assert new_versions[-1]["reason"] == "restore"


def test_restore_of_an_existing_card_updates_it(env):
    card = make(env, "Customer asks the price", "Version one.")
    env.client.patch(f"/api/v1/situations/{card['id']}", json={"do": "Version two."})
    versions = env.client.get(f"/api/v1/situations/versions?item_id={card['id']}").json()
    first = next(v for v in versions if v["content"].endswith("Version one."))
    res = env.client.post(f"/api/v1/situations/versions/{first['id']}/restore")
    assert res.status_code == 200 and res.json()["id"] == card["id"]
    assert cards(env.db)[0]["reply"] == "Version one."
    assert env.client.get(f"/api/v1/situations/versions?item_id={card['id']}").json()[0]["reason"] == "restore"


def test_restore_rejects_a_non_situation_version(env):
    v = env.db.add("knowledge_versions", tenant_id=T, kind="description", content="x", reason="edit")
    assert env.client.post(f"/api/v1/situations/versions/{v['id']}/restore").status_code == 404


# ---------- another business's card ----------

def test_other_tenants_card_is_404(env):
    theirs = env.db.add("ai_teach_items", tenant_id=OTHER, kind="answer", prompt="Their question",
                        reply="Their answer", match_key="their question", times_taught=1)
    their_version = env.db.add("knowledge_versions", tenant_id=OTHER, kind="situation", teach_item_id=theirs["id"],
                               content="WHEN: Their question\nDO: Their answer", reason="edit")
    assert env.client.patch(f"/api/v1/situations/{theirs['id']}", json={"do": "mine now"}).status_code == 404
    assert env.client.delete(f"/api/v1/situations/{theirs['id']}").status_code == 404
    assert env.client.post(f"/api/v1/situations/versions/{their_version['id']}/restore").status_code == 404
    assert env.client.get(f"/api/v1/situations/versions?item_id={theirs['id']}").json() == []
    row = env.db.rows("ai_teach_items")[0]
    assert (row["reply"], row["tenant_id"]) == ("Their answer", OTHER)
    assert [r for r in env.db.rows("knowledge_versions") if r["tenant_id"] == T] == []


# ---------- parse and bulk ----------

PASTE = """WHEN: Customer asks the price
DO: Say pricing is shared on a call.

WHEN: Customer asks for a refund
DO: Say sorry and hand over to the team.

WHEN: Customer says hello
"""


def test_parse_saves_nothing(env):
    res = env.client.post("/api/v1/situations/parse", json={"text": PASTE})
    assert res.status_code == 200
    body = res.json()
    assert len(body["cards"]) == 2 and len(body["problems"]) == 1
    assert cards(env.db) == [] and env.spy.embeds == []


def test_bulk_saves_good_blocks_only(env):
    res = env.client.post("/api/v1/situations/bulk", json={"text": PASTE})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["saved"] == 2 and len(body["problems"]) == 1
    assert len(cards(env.db)) == 2
    assert len([v for v in env.db.rows("knowledge_versions") if v["kind"] == "situation"]) == 2
    # TestClient runs background tasks before returning: one embed per saved card, one check in all.
    assert sorted(w for _, _, w in env.spy.embeds) == ["Customer asks for a refund", "Customer asks the price"]
    assert env.spy.checks == [T]


def test_bulk_moves_a_block_that_fails_to_save_into_problems(env):
    real = ai_teach.save_item

    def flaky(db, tenant_id, kind, prompt, reply, **kw):
        if "refund" in prompt:
            raise ai_teach.TeachError("Could not save that. Try again.", 409)
        return real(db, tenant_id, kind, prompt, reply, **kw)

    with patch.object(ai_teach, "save_item", flaky):
        body = env.client.post("/api/v1/situations/bulk", json={"text": PASTE}).json()
    assert body["saved"] == 1
    assert any("Could not save that" in p["error"] for p in body["problems"]) and len(body["problems"]) == 2


# ---------- background work ----------

def test_write_schedules_embed_and_check(env):
    bg = MagicMock()
    body = routes.CardIn(when="Customer asks the price", do="Share on a call.")
    ctx = {"tenant_id": T, "user_id": "u1", "role": "manager", "permissions": ["knowledge.manage"]}
    card = routes.create_card(body, bg, ctx)
    scheduled = [(c.args[0], c.args[1:]) for c in bg.add_task.call_args_list]
    assert (sit.embed_item, (T, card["id"], "Customer asks the price")) in scheduled
    assert (consistency.run_check_safely, (T,)) in scheduled


def test_edit_and_delete_schedule_a_check_and_clear_the_cache(env):
    card = make(env)
    env.spy.embeds.clear(); env.spy.checks.clear()
    with patch.object(ai_teach, "clear_cache", wraps=ai_teach.clear_cache) as cleared:
        env.client.patch(f"/api/v1/situations/{card['id']}", json={"when": "Customer asks the cost"})
        assert env.spy.embeds == [(T, card["id"], "Customer asks the cost")] and env.spy.checks == [T]
        env.client.delete(f"/api/v1/situations/{card['id']}")
        assert env.spy.checks == [T, T]
        assert cleared.call_args.args == (T,)


# ---------- the two older doors ----------

def test_teach_after_handover_saves_situation(env):
    env.as_role("owner")
    say = "s" * 600
    res = env.client.post("/api/v1/chats/teach", json={"when": "someone asks for a discount", "say": say})
    assert res.status_code == 200, res.text
    row = cards(env.db)[0]
    assert (row["kind"], row["source"], row["reply"]) == ("answer", "chat", say)
    assert env.spy.embeds == [(T, row["id"], "someone asks for a discount")]
    assert env.spy.checks == [T]
    assert any(v["kind"] == "situation" for v in env.db.rows("knowledge_versions"))
    assert env.client.post("/api/v1/chats/teach", json={"when": "someone asks again", "say": "z" * 801}).status_code == 422


def test_teach_has_no_description_fallback_any_more(env):
    env.as_role("owner")
    with patch.object(ai_teach, "save_item", side_effect=ai_teach.TableMissing()):
        res = env.client.post("/api/v1/chats/teach", json={"when": "someone asks a thing", "say": "answer here"})
    assert res.status_code == 503 and res.json()["detail"] == ai_teach.NOT_READY
    assert not hasattr(chat_actions, "save_description")


def test_couldnt_answer_answer_becomes_card(env):
    res = env.client.post("/api/v1/ai-setup/couldnt-answer/answer",
                          json={"question": "Do you deliver to Madurai?", "answer": "Yes, in 3 days."})
    assert res.status_code == 200, res.text
    row = cards(env.db)[0]
    assert (row["source"], row["prompt"], row["reply"]) == ("couldnt_answer", "Do you deliver to Madurai?", "Yes, in 3 days.")
    assert env.spy.embeds == [(T, row["id"], "Do you deliver to Madurai?")]
    assert env.spy.checks == [T]
    assert any(v["kind"] == "situation" and v["teach_item_id"] == row["id"] for v in env.db.rows("knowledge_versions"))


def test_teach_route_rejects_answer_kind(env):
    res = env.client.post("/api/v1/ai-teach/items", json={"kind": "answer", "prompt": "Open Sunday?", "reply": "Yes"})
    assert res.status_code == 410
    assert res.json()["detail"] == "Answers moved to Knowledge › Situations."
    assert cards(env.db) == []
    assert env.client.post("/api/v1/ai-teach/items", json={"kind": "word", "prompt": "pattu", "reply": "silk"}).status_code == 200
    assert env.client.post("/api/v1/ai-teach/items", json={"kind": "liked", "prompt": "hi", "reply": "hello"}).status_code == 200


def test_teach_route_rejects_editing_or_deleting_an_answer_but_lists_it(env):
    card = make(env)
    assert env.client.patch(f"/api/v1/ai-teach/items/{card['id']}", json={"reply": "x"}).status_code == 410
    assert env.client.delete(f"/api/v1/ai-teach/items/{card['id']}").status_code == 410
    assert cards(env.db)[0]["reply"] == card["do"]
    assert [i["id"] for i in env.client.get("/api/v1/ai-teach/items?kind=answer").json()] == [card["id"]]
    word = ai_teach.save_item(env.db, T, "word", "pattu", "silk")
    assert env.client.patch(f"/api/v1/ai-teach/items/{word['id']}", json={"reply": "silk saree"}).status_code == 200
    assert env.client.delete(f"/api/v1/ai-teach/items/{word['id']}").status_code == 200


# ---------- review fixes ----------

L1 = "11111111-1111-1111-1111-111111111111"


def test_restore_of_a_deleted_card_keeps_its_business_line(env):
    env.db.add("business_lines", tenant_id=T, id=L1, name="Silks", active=True)
    res = env.client.post("/api/v1/situations/", json={"when": "Customer asks the price", "do": "Share on a call.",
                                                       "business_line_id": L1})
    assert res.status_code == 200, res.text
    card = res.json()
    assert card["business_line_id"] == L1
    assert env.client.delete(f"/api/v1/situations/{card['id']}").status_code == 200
    deleted = next(v for v in env.client.get(f"/api/v1/situations/versions?item_id={card['id']}").json()
                   if v["reason"] == "delete")
    assert deleted["content"].endswith(f"\nLINE: {L1}")
    assert (deleted["when"], deleted["do"]) == ("Customer asks the price", "Share on a call.")   # LINE not part of DO
    env.db.rows("business_lines")[0]["active"] = False        # archived since: the id is still kept
    back = env.client.post(f"/api/v1/situations/versions/{deleted['id']}/restore")
    assert back.status_code == 200, back.text
    assert cards(env.db)[0]["business_line_id"] == L1
    assert back.json()["business_line_id"] == L1 and back.json()["do"] == "Share on a call."


def test_restore_of_an_old_version_without_a_line_line_still_works(env):
    v = env.db.add("knowledge_versions", tenant_id=T, kind="situation", teach_item_id="gone-id", reason="delete",
                   content="WHEN: Customer says hi\nDO: Say hello.")
    back = env.client.post(f"/api/v1/situations/versions/{v['id']}/restore")
    assert back.status_code == 200 and back.json()["business_line_id"] is None


def test_restore_of_a_shared_version_puts_a_labelled_card_back_in_shared(env):
    env.db.add("business_lines", tenant_id=T, id=L1, name="Silks", active=True)
    card = make(env, "Customer asks the price", "Version one.")           # Shared
    env.client.patch(f"/api/v1/situations/{card['id']}", json={"do": "Version two.", "business_line_id": L1})
    assert cards(env.db)[0]["business_line_id"] == L1
    versions = env.client.get(f"/api/v1/situations/versions?item_id={card['id']}").json()
    first = next(v for v in versions if v["content"].endswith("Version one."))
    back = env.client.post(f"/api/v1/situations/versions/{first['id']}/restore")
    assert back.status_code == 200, back.text
    assert cards(env.db)[0]["business_line_id"] is None and cards(env.db)[0]["reply"] == "Version one."


def test_restore_whose_business_was_deleted_lands_in_shared_not_a_500(env):
    env.db.add("business_lines", tenant_id=T, id=L1, name="Silks", active=True)
    card = env.client.post("/api/v1/situations/", json={"when": "Customer asks the price", "do": "Share on a call.",
                                                        "business_line_id": L1}).json()
    env.client.patch(f"/api/v1/situations/{card['id']}", json={"do": "Changed."})
    versions = env.client.get(f"/api/v1/situations/versions?item_id={card['id']}").json()
    old = next(v for v in versions if v["content"].endswith(f"Share on a call.\nLINE: {L1}"))
    env.db.rows("business_lines").clear()                    # the business is deleted now
    back = env.client.post(f"/api/v1/situations/versions/{old['id']}/restore")      # card still exists
    assert back.status_code == 200, back.text
    assert cards(env.db)[0]["business_line_id"] is None and cards(env.db)[0]["reply"] == "Share on a call."
    assert env.client.delete(f"/api/v1/situations/{card['id']}").status_code == 200
    dead = env.db.add("knowledge_versions", tenant_id=T, kind="situation", teach_item_id=card["id"], reason="delete",
                      content=f"WHEN: Customer asks the price\nDO: Share on a call.\nLINE: {L1}")
    again = env.client.post(f"/api/v1/situations/versions/{dead['id']}/restore")    # card gone: recreate
    assert again.status_code == 200, again.text
    assert again.json()["business_line_id"] is None


def test_delete_is_refused_when_its_history_cannot_be_saved(env):
    card = make(env)
    real = sit.knowledge_versions.save_situation_version

    def fail_on_delete(db, tenant_id, item_id, when, do, reason, user_id, line_id=None):
        if reason == "delete":
            raise RuntimeError("history table unavailable")
        return real(db, tenant_id, item_id, when, do, reason, user_id, line_id=line_id)

    with patch.object(sit.knowledge_versions, "save_situation_version", fail_on_delete):
        res = env.client.delete(f"/api/v1/situations/{card['id']}")
    assert res.status_code == 503
    assert res.json()["detail"] == "Could not save the history for this delete. Try again."
    assert len(cards(env.db)) == 1                              # not deleted
    assert env.spy.checks == [T]                                # only the create's check; the failed delete scheduled none


def test_create_and_edit_still_save_when_history_fails(env):
    with patch.object(sit.knowledge_versions, "save_situation_version", side_effect=RuntimeError("down")):
        card = make(env)
        res = env.client.patch(f"/api/v1/situations/{card['id']}", json={"do": "New answer."})
    assert res.status_code == 200 and cards(env.db)[0]["reply"] == "New answer."


def test_editing_the_when_clears_the_embedding_in_the_same_update(env):
    card = make(env)
    cards(env.db)[0]["when_embedding"] = "[0.1, 0.2]"
    env.spy.embeds.clear()
    patches = []
    real_update = ai_teach.update_item

    def spy_update(*a, **kw):
        patches.append(kw.get("extra"))
        return real_update(*a, **kw)

    with patch.object(ai_teach, "update_item", spy_update):
        res = env.client.patch(f"/api/v1/situations/{card['id']}", json={"when": "Customer asks what it costs"})
    assert res.status_code == 200
    assert patches == [{"when_embedding": None}]
    assert cards(env.db)[0]["when_embedding"] is None
    assert env.spy.embeds == [(T, card["id"], "Customer asks what it costs")]
    assert res.json()["has_embedding"] is False


def test_editing_only_the_do_keeps_the_embedding(env):
    card = make(env)
    cards(env.db)[0]["when_embedding"] = "[0.1, 0.2]"
    assert env.client.patch(f"/api/v1/situations/{card['id']}", json={"do": "Another answer."}).status_code == 200
    assert cards(env.db)[0]["when_embedding"] == "[0.1, 0.2]"
