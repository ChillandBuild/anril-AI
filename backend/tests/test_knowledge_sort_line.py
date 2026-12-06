"""Businesses on one number: auto-sort rule lines from a business's own file go to that
business's About, never the shared Business Description. Shared files (or a database
without migration 369) keep today's path."""
import asyncio
import logging

import pytest

from app.services import knowledge_docs
from app.services import knowledge_service as ks_svc
from app.services import knowledge_sort as ks
from app.services import knowledge_versions as kv
from knowledge_sort_helpers import T, add_doc, env  # noqa: F401  (env is a fixture)

LINE_A = "11111111-1111-1111-1111-111111111111"
BASE = "ABOUT US\nWe are AstroTamil.\n\nWHAT YOU MUST NEVER DO\n- Never predict."
RULE = "- Never promise security."


def _add_line(db, line_id=LINE_A, *, about="We sell books.", active=True, tenant=T):
    return db.add("business_lines", id=line_id, tenant_id=tenant, name="Books", blurb="", about=about,
                  position=0, active=active)


def _review(env, doc, *, proposed):
    base = kv.current_description_version(env.db, T)
    return env.db.add("knowledge_reviews", tenant_id=T, document_id=doc["id"], base_version_id=base["id"],
                      proposed_description=proposed, proposed_facts="Price 29.", conflicts=[], fact_disagreements=[])


def _apply(env, doc, review, *, is_owner=True):
    payload = ks.build_review_payload(env.db, T, doc["id"])
    choices = ks.ApplyChoices(base_version_id=payload["base_version_id"],
                              accepted_hunk_ids=[h["id"] for h in payload["hunks"]])
    return ks.apply_review(env.db, T, doc["id"], choices, user_id="u1", is_owner=is_owner)


def _about(env, line_id=LINE_A):
    return next(r for r in env.db.rows("business_lines") if r["id"] == line_id)["about"]


def test_line_doc_rules_go_to_line_about(env):
    env.set_description(BASE)
    _add_line(env.db)
    doc = add_doc(env.db, business_line_id=LINE_A)
    review = _review(env, doc, proposed=BASE + "\n" + RULE)

    result = _apply(env, doc, review)

    assert _about(env) == "We sell books.\n" + RULE
    assert env.description() == BASE
    assert result["description_changed"] is False
    saved = env.db.rows("knowledge_documents")[0]
    assert saved["rule_lines"] == [RULE] and saved["status"] == "indexed" and saved["full_text"] == "Price 29."
    assert env.db.rows("knowledge_reviews")[0]["status"] == "applied"


def test_shared_doc_rules_go_to_description(env):
    env.set_description(BASE)
    _add_line(env.db)
    doc = add_doc(env.db, business_line_id=None)
    review = _review(env, doc, proposed=BASE + "\n" + RULE)

    result = _apply(env, doc, review)

    assert env.description().endswith(RULE)
    assert _about(env) == "We sell books."
    assert result["description_changed"] is True


def test_doc_without_the_column_takes_todays_path(env):
    """A database without migration 369: the row has no business_line_id key at all."""
    env.set_description(BASE)
    doc = add_doc(env.db)
    review = _review(env, doc, proposed=BASE + "\n" + RULE)
    _apply(env, doc, review)
    assert env.description().endswith(RULE)


def test_about_capped_at_4000(env, caplog):
    env.set_description(BASE)
    old = "\n".join(f"- old rule {i:03d} " + "x" * 80 for i in range(45))   # ~4,000 chars
    _add_line(env.db, about=old)
    doc = add_doc(env.db, business_line_id=LINE_A)
    review = _review(env, doc, proposed=BASE + "\n" + RULE)

    with caplog.at_level(logging.WARNING):
        _apply(env, doc, review)

    about = _about(env)
    assert len(about) <= 4000
    assert about.endswith(RULE)                     # the newest line is kept
    assert "- old rule 000" not in about            # the oldest went first
    assert "- old rule 044" in about
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and LINE_A in r.getMessage()]
    assert len(warnings) == 1 and T in warnings[0].getMessage()


def test_lines_already_in_about_are_not_added_twice(env):
    env.set_description(BASE)
    _add_line(env.db, about="We sell books.\n- never promise security.")
    doc = add_doc(env.db, business_line_id=LINE_A)
    review = _review(env, doc, proposed=BASE + "\n" + RULE)
    _apply(env, doc, review)
    assert _about(env) == "We sell books.\n- never promise security."
    # The owner typed that line; this file did not add it, so deleting the file must not remove it.
    assert env.db.rows("knowledge_documents")[0]["rule_lines"] == []


@pytest.mark.parametrize("about", ["We sell books.\n\nShips in 3 days.", "We sell books.\n", "We sell books.\n\n\nShips in 3 days.\n\n"])
def test_no_new_rules_leaves_the_about_byte_for_byte_and_needs_no_owner(env, about):
    env.set_description(BASE)
    _add_line(env.db, about=about)
    doc = add_doc(env.db, business_line_id=LINE_A)
    review = _review(env, doc, proposed=BASE)     # the file adds no rules at all

    _apply(env, doc, review, is_owner=False)       # a non-owner is not refused

    assert _about(env) == about


def test_merge_about_with_nothing_to_add_returns_the_text_unchanged():
    about = "We sell books.\n\nShips in 3 days.\n"
    assert ks._merge_about(T, LINE_A, about, [])[0] == about
    assert ks._merge_about(T, LINE_A, about, [])[1] == []


def test_new_rules_are_appended_without_reformatting_the_owners_text(env):
    env.set_description(BASE)
    _add_line(env.db, about="We sell books.\n\nShips in 3 days.\n")
    doc = add_doc(env.db, business_line_id=LINE_A)
    _apply(env, doc, _review(env, doc, proposed=BASE + "\n" + RULE))
    assert _about(env) == "We sell books.\n\nShips in 3 days.\n" + RULE
    assert env.db.rows("knowledge_documents")[0]["rule_lines"] == [RULE]


def test_archived_line_rules_not_shared(env, caplog):
    env.set_description(BASE)
    _add_line(env.db, active=False)
    doc = add_doc(env.db, business_line_id=LINE_A)
    review = _review(env, doc, proposed=BASE + "\n" + RULE)

    with caplog.at_level(logging.WARNING):
        _apply(env, doc, review)

    assert env.description() == BASE                 # never leaks to everyone
    assert _about(env) == "We sell books."
    assert env.db.rows("knowledge_reviews")[0]["status"] == "applied"
    assert env.db.rows("knowledge_documents")[0]["status"] == "indexed"
    assert env.db.rows("knowledge_documents")[0]["rule_lines"] == []   # written nowhere, so claimed nowhere
    assert any(LINE_A in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)


def test_another_tenants_line_is_not_written(env):
    env.set_description(BASE)
    _add_line(env.db, tenant="tenant-2")
    doc = add_doc(env.db, business_line_id=LINE_A)
    review = _review(env, doc, proposed=BASE + "\n" + RULE)
    _apply(env, doc, review)
    assert env.description() == BASE
    assert _about(env) == "We sell books."


def test_non_owner_cannot_change_a_line_about(env):
    env.set_description(BASE)
    _add_line(env.db)
    doc = add_doc(env.db, business_line_id=LINE_A)
    review = _review(env, doc, proposed=BASE + "\n" + RULE)
    with pytest.raises(ks.OwnerRequiredError):
        _apply(env, doc, review, is_owner=False)
    assert _about(env) == "We sell books."
    assert env.db.rows("knowledge_reviews")[0]["status"] != "applied"


# ── _doc_line_id: only "column missing" means Shared ─────────────────────────

class _Boom:
    def __init__(self, message):
        self.message = message

    def table(self, name):
        raise RuntimeError(self.message)


def test_doc_line_id_missing_column_means_shared():
    err = "column knowledge_documents.business_line_id does not exist"
    assert ks._doc_line_id(_Boom(err), T, "d1") is None


def test_doc_line_id_does_not_swallow_other_errors():
    with pytest.raises(RuntimeError):
        ks._doc_line_id(_Boom("connection reset by peer"), T, "d1")


def test_index_facts_still_falls_back_when_the_lookup_fails(monkeypatch, caplog):
    async def never(*a, **k):
        raise AssertionError("must not index a file whose business is unknown")

    monkeypatch.setattr(knowledge_docs, "get_supabase", lambda: _Boom("connection reset by peer"))
    monkeypatch.setattr(ks_svc, "_index_chunks", never)
    with caplog.at_level(logging.ERROR):
        asyncio.run(ks.index_facts(T, "d1", "some facts", None))   # no exception escapes
    # the failure must be the faked connection reset, not some other error on the way
    assert any("embedding failed" in r.getMessage() and "connection reset by peer" in r.getMessage()
               for r in caplog.records)


def test_reindex_does_not_treat_a_transient_error_as_a_missing_column(monkeypatch):
    class Flaky:
        def table(self, name):
            raise RuntimeError("connection reset by peer")

    monkeypatch.setattr(ks_svc, "get_supabase", lambda: Flaky())
    with pytest.raises(RuntimeError):
        asyncio.run(ks_svc.reindex_tenant(T))


# ── deleting a business's file trims that business's About ───────────────────

def test_delete_line_doc_trims_line_about(env, monkeypatch):
    monkeypatch.setattr(ks, "delete_document_row", lambda db, t, d: env.db.table("knowledge_documents").delete().eq("id", d).execute())
    env.set_description(BASE + "\n" + RULE)         # a shared line that happens to match: must stay
    _add_line(env.db, about="We sell books.\n" + RULE + "\n- Ships in 3 days.")
    doc = add_doc(env.db, business_line_id=LINE_A, rule_lines=[RULE], full_text="x")

    result = ks.delete_document(env.db, T, doc["id"], base_version_id=None, remove_edited=[], user_id="u1", is_owner=True)

    assert _about(env) == "We sell books.\n- Ships in 3 days."
    assert env.description().endswith(RULE)
    assert result["description_changed"] is False
    assert env.db.rows("knowledge_documents") == []


def test_delete_shared_doc_still_trims_the_description(env, monkeypatch):
    monkeypatch.setattr(ks, "delete_document_row", lambda db, t, d: env.db.table("knowledge_documents").delete().eq("id", d).execute())
    env.set_description(BASE + "\n" + RULE)
    _add_line(env.db, about="We sell books.\n" + RULE)
    doc = add_doc(env.db, rule_lines=[RULE], full_text="x")

    result = ks.delete_document(env.db, T, doc["id"], base_version_id=None, remove_edited=[], user_id="u1", is_owner=True)

    assert RULE not in env.description()
    assert RULE in _about(env)
    assert result["description_changed"] is True


# ── moving a sorted file to another business moves its rules too ─────────────

LINE_B = "22222222-2222-2222-2222-222222222222"
RULE2 = "- Never share phone numbers."


def _add_named_line(db, line_id, about):
    return db.add("business_lines", id=line_id, tenant_id=T, name=line_id[:4], blurb="", about=about,
                  position=1, active=True)


def _doc_row(env):
    return env.db.rows("knowledge_documents")[0]


def test_relabel_a_to_b_moves_the_rules_between_abouts(env):
    env.set_description(BASE)
    _add_line(env.db, about="We sell books.\n" + RULE + "\n" + RULE2)
    _add_named_line(env.db, LINE_B, "One-to-one calls.")
    doc = add_doc(env.db, business_line_id=LINE_A, rule_lines=[RULE, RULE2])

    ks.relabel_document(env.db, T, doc["id"], LINE_B, user_id="u1", is_owner=True)

    assert _about(env, LINE_A) == "We sell books."
    assert _about(env, LINE_B) == "One-to-one calls.\n" + RULE + "\n" + RULE2
    assert env.description() == BASE
    assert _doc_row(env)["business_line_id"] == LINE_B
    assert _doc_row(env)["rule_lines"] == [RULE, RULE2]


def test_relabel_shared_to_a_moves_the_rules_out_of_the_description(env):
    env.set_description(BASE + "\n" + RULE)
    _add_line(env.db, about="We sell books.")
    doc = add_doc(env.db, business_line_id=None, rule_lines=[RULE])

    ks.relabel_document(env.db, T, doc["id"], LINE_A, user_id="u1", is_owner=True)

    assert RULE not in env.description() and env.description() == BASE
    assert _about(env) == "We sell books.\n" + RULE
    assert _doc_row(env)["rule_lines"] == [RULE]
    assert kv.current_description_version(env.db, T)["reason"] == "edit"


def test_relabel_a_to_shared_moves_the_rules_into_the_description(env):
    env.set_description(BASE)
    _add_line(env.db, about="We sell books.\n" + RULE)
    doc = add_doc(env.db, business_line_id=LINE_A, rule_lines=[RULE])

    ks.relabel_document(env.db, T, doc["id"], None, user_id="u1", is_owner=True)

    assert _about(env) == "We sell books."
    assert env.description() == BASE + "\n" + RULE
    assert _doc_row(env)["business_line_id"] is None and _doc_row(env)["rule_lines"] == [RULE]


def test_relabel_keeps_lines_another_file_also_claims(env):
    env.set_description(BASE + "\n" + RULE + "\n" + RULE2)
    _add_line(env.db, about="We sell books.")
    doc = add_doc(env.db, business_line_id=None, rule_lines=[RULE, RULE2])
    add_doc(env.db, business_line_id=None, rule_lines=[RULE2])

    ks.relabel_document(env.db, T, doc["id"], LINE_A, user_id="u1", is_owner=True)

    assert RULE not in env.description() and RULE2 in env.description()
    assert _about(env) == "We sell books.\n" + RULE + "\n" + RULE2


def test_relabel_only_moves_lines_still_in_the_old_place(env):
    """A rule the owner already deleted from the About is not brought back elsewhere."""
    env.set_description(BASE)
    _add_line(env.db, about="We sell books.\n" + RULE)
    _add_named_line(env.db, LINE_B, "Calls.")
    doc = add_doc(env.db, business_line_id=LINE_A, rule_lines=[RULE, RULE2])

    ks.relabel_document(env.db, T, doc["id"], LINE_B, user_id="u1", is_owner=True)

    assert _about(env, LINE_B) == "Calls.\n" + RULE
    assert _doc_row(env)["rule_lines"] == [RULE]


def test_relabel_by_a_non_owner_is_refused_when_text_changes(env):
    env.set_description(BASE)
    _add_line(env.db, about="We sell books.\n" + RULE)
    _add_named_line(env.db, LINE_B, "Calls.")
    doc = add_doc(env.db, business_line_id=LINE_A, rule_lines=[RULE])

    with pytest.raises(ks.OwnerRequiredError):
        ks.relabel_document(env.db, T, doc["id"], LINE_B, user_id="u1", is_owner=False)

    assert _about(env, LINE_A) == "We sell books.\n" + RULE and _about(env, LINE_B) == "Calls."
    assert _doc_row(env)["business_line_id"] == LINE_A


def test_relabel_by_a_non_owner_is_fine_when_no_text_changes(env):
    env.set_description(BASE)
    _add_line(env.db)
    _add_named_line(env.db, LINE_B, "Calls.")
    doc = add_doc(env.db, business_line_id=LINE_A, rule_lines=[])

    ks.relabel_document(env.db, T, doc["id"], LINE_B, user_id="u1", is_owner=False)

    assert _doc_row(env)["business_line_id"] == LINE_B


def test_delete_after_relabel_trims_the_new_place(env, monkeypatch):
    monkeypatch.setattr(ks, "delete_document_row", lambda db, t, d: env.db.table("knowledge_documents").delete().eq("id", d).execute())
    env.set_description(BASE + "\n" + RULE)
    _add_line(env.db, about="We sell books.")
    doc = add_doc(env.db, business_line_id=None, rule_lines=[RULE], full_text="x")

    ks.relabel_document(env.db, T, doc["id"], LINE_A, user_id="u1", is_owner=True)
    ks.delete_document(env.db, T, doc["id"], base_version_id=None, remove_edited=[], user_id="u1", is_owner=True)

    assert _about(env) == "We sell books."
    assert env.description() == BASE


def _break_about_write(env, monkeypatch, when):
    """business_lines updates whose new About text matches `when` raise, like a dropped connection."""
    real_table = env.db.table

    def table(name):
        q = real_table(name)
        if name == "business_lines":
            real_update = q.update

            def update(payload):
                if "about" in payload and when(payload["about"]):
                    raise RuntimeError("connection dropped")
                return real_update(payload)
            q.update = update
        return q
    monkeypatch.setattr(env.db, "table", table)


def test_relabel_old_place_trim_failing_loses_nothing(env, monkeypatch):
    env.set_description(BASE)
    _add_line(env.db, about="We sell books.\n" + RULE)
    _add_named_line(env.db, LINE_B, "One-to-one calls.")
    doc = add_doc(env.db, business_line_id=LINE_A, rule_lines=[RULE])
    _break_about_write(env, monkeypatch, lambda about: about == "We sell books.")

    with pytest.raises(RuntimeError):
        ks.relabel_document(env.db, T, doc["id"], LINE_B, user_id="u1", is_owner=True)

    assert _about(env, LINE_B) == "One-to-one calls.\n" + RULE   # the rules reached the new place
    assert _doc_row(env)["business_line_id"] == LINE_B and _doc_row(env)["rule_lines"] == [RULE]
    assert RULE in _about(env, LINE_A)                            # a harmless duplicate, nothing lost


def test_relabel_first_write_failing_changes_nothing(env, monkeypatch):
    env.set_description(BASE)
    _add_line(env.db, about="We sell books.\n" + RULE)
    _add_named_line(env.db, LINE_B, "One-to-one calls.")
    doc = add_doc(env.db, business_line_id=LINE_A, rule_lines=[RULE])
    _break_about_write(env, monkeypatch, lambda about: about.startswith("One-to-one calls."))

    with pytest.raises(RuntimeError):
        ks.relabel_document(env.db, T, doc["id"], LINE_B, user_id="u1", is_owner=True)

    assert _about(env, LINE_A) == "We sell books.\n" + RULE and _about(env, LINE_B) == "One-to-one calls."
    assert _doc_row(env)["business_line_id"] == LINE_A and _doc_row(env)["rule_lines"] == [RULE]


def test_relabel_never_trims_the_new_about_to_fit(env):
    env.set_description(BASE)
    _add_line(env.db, about="We sell books.\n" + RULE)
    full = "x" * (ks.ABOUT_MAX - 5)
    env.db.add("business_lines", id=LINE_B, tenant_id=T, name="Calls", blurb="", about=full, position=1, active=True)
    doc = add_doc(env.db, business_line_id=LINE_A, rule_lines=[RULE])

    with pytest.raises(ks.KnowledgeError) as e:
        ks.relabel_document(env.db, T, doc["id"], LINE_B, user_id="u1", is_owner=True)

    assert e.value.status == 400
    assert str(e.value) == "Calls About would go over 4,000 characters. Shorten it first, then move this file."
    assert _about(env, LINE_B) == full and _about(env, LINE_A) == "We sell books.\n" + RULE
    assert _doc_row(env)["business_line_id"] == LINE_A
