"""The consistency checker as the guard (Task 10): plain-rule checks for the business phone, the open
hours and rupee figures in Situations, one AI pass that also compares Profile vs file, file vs file and
Situation vs Profile, and a "pick which line to keep" fix. Fakes only: no network, no live database."""
import asyncio
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies.tenant import get_tenant_and_role
from app.routes import consistency as routes
from app.services import ai_teach, consistency, knowledge_docs, open_hours
from app.services import knowledge_versions as kv
from fake_supabase import FakeSupabase

T = "t1"
PHONE = "+91 90473 70380"
SELLING = {"enabled": True, "fields": [], "packages": [{"key": "site", "name": "Website", "amount_paise": 699900}]}
HOURS = open_hours.clean({"hours": {str(d): [["10:00", "18:00"]] for d in range(6)}})


def _src(**over):
    base = {
        "description": "", "handover_line": "", "config": {"enabled": False}, "selling": False, "catalog": [],
        "documents": [], "situations": [], "phone": PHONE, "hours_cfg": HOURS, "hours": open_hours.summary(HOURS),
    }
    return {**base, **over}


def _doc(doc_id, name, text):
    return {"id": doc_id, "name": name, "text": text, "editable": True}


def _card(card_id, when, do):
    return {"id": card_id, "when": when, "do": do}


class TestPhone:
    def test_phone_mismatch_flagged(self):
        issues = consistency.phone_issues(_src(description="ABOUT US\nCall us on +91 90000 00000 any time."))
        assert len(issues) == 1
        assert issues[0]["where"] == "description" and issues[0]["topic"] == "Phone number"
        assert "90000 00000" in issues[0]["quote"] and PHONE in issues[0]["truth"]
        assert issues[0]["proposed"] is None

    def test_same_phone_formats_not_flagged(self):
        src = _src(description="Call 90473 70380 now.", documents=[_doc("d1", "kb.docx", "WhatsApp +919047370380.")],
                   situations=[_card("s1", "wants a call", "Give 0 90473-70380 and say we call back.")])
        assert consistency.phone_issues(src) == []

    def test_wrong_number_in_a_situation_and_a_file_is_flagged_with_their_source(self):
        src = _src(documents=[_doc("d1", "kb.docx", "Office: 98400 11111.")],
                   situations=[_card("s1", "asks for the number", "Tell them to call 9876543210.")])
        got = {(i["where"], i["document_id"]) for i in consistency.phone_issues(src)}
        assert got == {("knowledge", "d1"), ("situation", "s1")}

    @pytest.mark.parametrize("line", [
        "Pay via UPI 9876543210@ybl.",
        "Order id 7012345678 ships today.",
        "Our Anna Nagar branch: 9444012345.",
        "Call us on 9876543210",
    ])
    def test_phone_issues_are_flag_only_never_a_rewrite(self, line):
        """A UPI id, an order id or a branch number is not the business phone: never offer to rewrite it."""
        issues = consistency.phone_issues(_src(description=line))
        assert all(i["proposed"] is None for i in issues)

    def test_no_business_phone_means_nothing_to_compare(self):
        assert consistency.phone_issues(_src(phone=None, description="Call 9876543210.")) == []

    @pytest.mark.parametrize("line", [
        "Founded in 2019 and we serve 1234567890 customers' orders.",      # starts with 1: not a mobile
        "Packages start at ₹4,999 and go to ₹1,00,000.",
        "Call our UK office on +44 7911 123456.",                         # another country's number
        "Order 12345 was shipped on 12-11-2026.",
    ])
    def test_prices_years_and_foreign_numbers_are_not_phones(self, line):
        assert consistency.phone_issues(_src(description=line)) == []


class TestHours:
    @pytest.mark.parametrize("line", ["We are open Mon-Sat 9 to 5.", "Open Mon-Sat, 9am-5pm.", "Hours: 9:30 am to 7 pm daily."])
    def test_a_range_that_is_not_the_setting_is_flagged(self, line):
        issues = consistency.hours_issues(_src(description=line))
        assert len(issues) == 1 and issues[0]["where"] == "description" and issues[0]["topic"].startswith("Opening hours")
        assert "Mon–Sat, 10 AM–6 PM" in issues[0]["truth"]

    def test_hours_mismatch_flagged(self):
        assert len(consistency.hours_issues(_src(description="Mon-Sat 9 to 5"))) == 1

    @pytest.mark.parametrize("line", ["Open 10 AM–6 PM.", "Mon-Sat 10am-6pm", "We open 10 to 6 on weekdays."])
    def test_a_range_that_matches_is_fine(self, line):
        assert consistency.hours_issues(_src(description=line)) == []

    def test_nothing_to_compare_when_hours_are_not_set_or_the_line_has_no_range(self):
        assert consistency.hours_issues(_src(description="Open 9 to 5.", hours_cfg=open_hours.clean(None) | {"set": False})) == []
        assert consistency.hours_issues(_src(description="We open early and close late.")) == []

    def test_only_the_profile_is_checked(self):
        src = _src(documents=[_doc("d1", "kb.docx", "Open 9 to 5.")], situations=[_card("s1", "hours?", "We are open 9 to 5.")])
        assert consistency.hours_issues(src) == []


class TestSituationPrices:
    def test_situation_rupee_not_sold_flagged(self):
        src = _src(config=SELLING, selling=True, situations=[_card("s1", "asks the price", "Tell them it is ₹4,999 only.")])
        issues = consistency.price_issues(src)
        assert [(i["where"], i["document_id"], i["document_name"]) for i in issues] == [("situation", "s1", "asks the price")]
        assert "₹4999" in issues[0]["topic"] and "₹6999" in issues[0]["truth"]

    def test_a_sold_price_in_a_situation_is_fine(self):
        src = _src(config=SELLING, selling=True, situations=[_card("s1", "asks the price", "It is ₹6,999.")])
        assert consistency.price_issues(src) == []


PROFILE = "ABOUT US\nWe build websites.\nREFUNDS\nWe refund within 3 days.\nWHAT YOU MUST NEVER DO\nNever promise a refund after delivery."
REFUND_A = "Refunds are made within 7 days."
REFUND_B = "Refunds are made within 3 days."


def _pair_src():
    return _src(description=PROFILE,
                documents=[_doc("d1", "terms.docx", f"Delivery: 5 days.\n{REFUND_A}"), _doc("d2", "faq.docx", f"FAQ\n{REFUND_B}")],
                situations=[_card("s1", "wants a refund", "Promise a refund after delivery.")])


def _side(where, name, quote):
    return {"where": where, "document_name": name, "quote": quote}


class TestPairValidation:
    def test_ai_pair_issue_kept_only_if_both_quotes_exist(self):
        good = {"a": _side("knowledge", "terms.docx", REFUND_A), "b": _side("knowledge", "faq.docx", REFUND_B),
                "topic": "Refund period"}
        missing_quote = {"a": _side("knowledge", "terms.docx", REFUND_A), "b": _side("knowledge", "faq.docx", "Refund in 1 day."),
                         "topic": "x"}
        wrong_source = {"a": _side("knowledge", "terms.docx", REFUND_B), "b": _side("description", None, "We refund within 3 days."),
                        "topic": "x"}
        out = consistency.validate_pairs([good, missing_quote, wrong_source, "junk", {"a": {}, "b": {}}], _pair_src())
        assert len(out) == 1
        pair = out[0]
        assert pair["kind"] == "pair" and pair["where"] == "pair" and pair["pick"] is True and pair["topic"] == "Refund period"
        assert pair["a"] == {"where": "knowledge", "document_id": "d1", "document_name": "terms.docx", "quote": REFUND_A}
        assert pair["b"]["document_id"] == "d2" and pair["b"]["quote"] == REFUND_B

    def test_profile_vs_file_and_situation_vs_profile_pairs_resolve_their_sources(self):
        pairs = [
            {"a": _side("description", None, "We refund within 3 days."), "b": _side("knowledge", "terms.docx", REFUND_A), "topic": "t"},
            {"a": _side("situation", "wants a refund", "Promise a refund after delivery."),
             "b": _side("description", None, "Never promise a refund after delivery."), "topic": "t2"},
        ]
        out = consistency.validate_pairs(pairs, _pair_src())
        assert [(p["a"]["where"], p["b"]["where"]) for p in out] == [("description", "knowledge"), ("situation", "description")]
        assert out[1]["a"]["document_id"] == "s1" and out[1]["a"]["document_name"] == "wants a refund"

    def test_a_line_cannot_disagree_with_itself(self):
        same = {"a": _side("knowledge", "terms.docx", REFUND_A), "b": _side("knowledge", "terms.docx", REFUND_A), "topic": "x"}
        assert consistency.validate_pairs([same], _pair_src()) == []

    def test_pair_id_ignores_the_order_of_the_two_sides(self):
        ab = consistency.validate_pairs([{"a": _side("knowledge", "terms.docx", REFUND_A),
                                          "b": _side("knowledge", "faq.docx", REFUND_B), "topic": "t"}], _pair_src())[0]
        ba = consistency.validate_pairs([{"a": _side("knowledge", "faq.docx", REFUND_B),
                                          "b": _side("knowledge", "terms.docx", REFUND_A), "topic": "t"}], _pair_src())[0]
        assert consistency.issue_key(ab) == consistency.issue_key(ba)
        assert len(consistency.merge([], [ab, ba])) == 1

    def test_the_prompt_carries_situations_and_the_three_comparisons(self):
        prompt = consistency._user_prompt(_pair_src(), [])
        assert "SITUATIONS" in prompt and "WHEN: wants a refund" in prompt and "DO: Promise a refund after delivery." in prompt
        for word in ("pairs", "DESCRIPTION", "another KNOWLEDGE file", "never-rule", "SITUATION"):
            assert word in consistency._SYSTEM


class World:
    """A fake database with two files, a Profile and a Situation, and the report held in memory."""

    def __init__(self, monkeypatch, issues):
        self.db = FakeSupabase()
        for doc_id, name, text in (("d1", "terms.docx", f"Delivery: 5 days.\n{REFUND_A}"), ("d2", "faq.docx", f"FAQ\n{REFUND_B}")):
            self.db.add("knowledge_documents", id=doc_id, tenant_id=T, name=name, status="indexed", full_text=text)
        self.db.add("ai_teach_items", id="s1", tenant_id=T, kind="answer", prompt="wants a refund",
                    reply="Promise a refund after delivery. Say sorry.", match_key=ai_teach.match_key("wants a refund"))
        self.report = {"issues": issues, "dismissed": [], "checked_at": "c1", "fingerprint": "f"}
        self.description = PROFILE
        self.profile_saves: list[str] = []
        monkeypatch.setattr(consistency, "load_report", lambda tenant_id: self.report)
        monkeypatch.setattr(consistency, "_save_report", lambda tenant_id, report: setattr(self, "report", report))
        monkeypatch.setattr(consistency, "gather", lambda db, tenant_id: _pair_src())
        monkeypatch.setattr(kv, "current_description", lambda tenant_id: self.description)
        monkeypatch.setattr(kv, "save_description", lambda db, t, text, reason, user: (
            self.profile_saves.append(text), setattr(self, "description", text)))

    def text(self, doc_id):
        return next(r for r in self.db.rows("knowledge_documents") if r["id"] == doc_id)["full_text"]


def _pair(pair_id, a, b):
    return {"id": pair_id, "kind": "pair", "where": "pair", "pick": True, "topic": "Refund period", "a": a, "b": b,
            "document_id": None, "document_name": None, "editable": True, "truth": "Pick the line to keep", "proposed": None}


def _k(doc_id, name, quote):
    return {"where": "knowledge", "document_id": doc_id, "document_name": name, "quote": quote}


FILE_PAIR = _pair("fp", _k("d1", "terms.docx", REFUND_A), _k("d2", "faq.docx", REFUND_B))


class TestPickFix:
    def test_pick_fix_rewrites_other_side(self, monkeypatch):
        w = World(monkeypatch, [FILE_PAIR])
        result = consistency.apply_fix(w.db, T, "fp", user_id="u1", is_owner=False, keep="a")
        assert w.text("d2") == f"FAQ\n{REFUND_A}" and w.text("d1") == f"Delivery: 5 days.\n{REFUND_A}"
        versions = [v for v in w.db.rows("knowledge_versions") if v["document_id"] == "d2"]
        assert [(v["kind"], v["content"]) for v in versions] == [("facts", f"FAQ\n{REFUND_A}")]
        assert result["where"] == "knowledge" and result["document_id"] == "d2"
        assert w.report["issues"] == []

    def test_keep_b_rewrites_side_a(self, monkeypatch):
        w = World(monkeypatch, [FILE_PAIR])
        consistency.apply_fix(w.db, T, "fp", user_id="u1", is_owner=False, keep="b")
        assert w.text("d1") == f"Delivery: 5 days.\n{REFUND_B}" and w.text("d2") == f"FAQ\n{REFUND_B}"

    def test_a_pick_issue_needs_a_choice(self, monkeypatch):
        w = World(monkeypatch, [FILE_PAIR])
        for keep in (None, "c"):
            with pytest.raises(consistency.FixError) as e:
                consistency.apply_fix(w.db, T, "fp", user_id="u1", is_owner=True, keep=keep)
            assert e.value.status == 400 and str(e.value) == "Choose which line to keep."
        assert w.report["issues"] == [FILE_PAIR]

    def test_the_kept_line_is_the_clients_own_text_so_the_new_number_check_is_skipped(self, monkeypatch):
        w = World(monkeypatch, [_pair("fp", _k("d1", "terms.docx", "Delivery: 5 days."), _k("d2", "faq.docx", REFUND_B))])
        consistency.apply_fix(w.db, T, "fp", user_id="u1", is_owner=True, keep="a")
        assert w.text("d2") == "FAQ\nDelivery: 5 days."

    def test_pick_fix_on_a_situation_goes_through_edit_card_with_a_version(self, monkeypatch):
        situation = {"where": "situation", "document_id": "s1", "document_name": "wants a refund",
                     "quote": "Promise a refund after delivery."}
        never = {"where": "description", "document_id": None, "document_name": None,
                 "quote": "Never promise a refund after delivery."}
        w = World(monkeypatch, [_pair("sp", situation, never)])
        consistency.apply_fix(w.db, T, "sp", user_id="u1", is_owner=True, keep="b")
        card = next(r for r in w.db.rows("ai_teach_items") if r["id"] == "s1")
        assert card["reply"] == "Never promise a refund after delivery. Say sorry." and card["prompt"] == "wants a refund"
        assert any(v["kind"] == "situation" and v["teach_item_id"] == "s1" for v in w.db.rows("knowledge_versions"))
        assert w.profile_saves == []

    def test_a_pick_fix_that_rewrites_the_profile_is_owner_only(self, monkeypatch):
        situation = {"where": "situation", "document_id": "s1", "document_name": "wants a refund",
                     "quote": "Promise a refund after delivery."}
        never = {"where": "description", "document_id": None, "document_name": None,
                 "quote": "Never promise a refund after delivery."}
        w = World(monkeypatch, [_pair("sp", situation, never)])
        with pytest.raises(consistency.FixError) as e:
            consistency.apply_fix(w.db, T, "sp", user_id="u1", is_owner=False, keep="a")
        assert e.value.status == 403 and str(e.value) == "Only an owner can change the Profile"
        assert w.profile_saves == [] and w.report["issues"] != []
        consistency.apply_fix(w.db, T, "sp", user_id="u1", is_owner=True, keep="a")
        assert "Promise a refund after delivery." in w.profile_saves[0]

    def test_a_manager_may_keep_the_profile_line_and_fix_the_file(self, monkeypatch):
        pair = _pair("pf", {"where": "description", "document_id": None, "document_name": None,
                            "quote": "We refund within 3 days."}, _k("d1", "terms.docx", REFUND_A))
        w = World(monkeypatch, [pair])
        consistency.apply_fix(w.db, T, "pf", user_id="u1", is_owner=False, keep="a")
        assert w.text("d1") == "Delivery: 5 days.\nWe refund within 3 days." and w.profile_saves == []

    def test_a_kept_line_that_has_changed_since_the_check_is_not_copied(self, monkeypatch):
        w = World(monkeypatch, [FILE_PAIR])
        monkeypatch.setattr(consistency, "gather", lambda db, tenant_id: _src(documents=[_doc("d1", "terms.docx", "Refunds are gone.")]))
        with pytest.raises(consistency.FixError) as e:
            consistency.apply_fix(w.db, T, "fp", user_id="u1", is_owner=True, keep="a")
        assert e.value.status == 409 and w.text("d2") == f"FAQ\n{REFUND_B}"

    def test_a_changed_line_is_a_conflict_not_a_guess(self, monkeypatch):
        w = World(monkeypatch, [FILE_PAIR])
        w.db.rows("knowledge_documents")[1]["full_text"] = "FAQ\nSomething else entirely."
        with pytest.raises(consistency.FixError) as e:
            consistency.apply_fix(w.db, T, "fp", user_id="u1", is_owner=True, keep="a")
        assert e.value.status == 409

    def test_manager_profile_fix_403_message(self, monkeypatch):
        issue = {"id": "i1", "kind": "other", "where": "description", "quote": "We refund within 3 days.",
                 "proposed": "", "editable": True, "document_id": None}
        w = World(monkeypatch, [issue])
        app = FastAPI()
        app.include_router(routes.router, prefix="/c")
        ctx = {"tenant_id": T, "role": "manager", "user_id": "u1", "caller_id": None, "permissions": ["knowledge.manage"]}
        app.dependency_overrides[get_tenant_and_role] = lambda: ctx
        monkeypatch.setattr(routes, "get_supabase", lambda: w.db)
        res = TestClient(app).post("/c/issues/i1/fix", json={})
        assert res.status_code == 403 and res.json()["detail"] == "Only an owner can change the Profile"
        assert w.profile_saves == []

    def test_the_fix_route_passes_keep_through(self, monkeypatch):
        w = World(monkeypatch, [FILE_PAIR])
        app = FastAPI()
        app.include_router(routes.router, prefix="/c")
        ctx = {"tenant_id": T, "role": "manager", "user_id": "u1", "caller_id": None, "permissions": ["knowledge.manage"]}
        app.dependency_overrides[get_tenant_and_role] = lambda: ctx
        monkeypatch.setattr(routes, "get_supabase", lambda: w.db)
        indexed, rechecked = [], []

        async def fake_index(*args):
            indexed.append(args)

        async def fake_check(tenant_id):
            rechecked.append(tenant_id)

        monkeypatch.setattr(knowledge_docs, "index_facts", fake_index)
        monkeypatch.setattr(consistency, "run_check_safely", fake_check)
        client = TestClient(app)
        assert client.post("/c/issues/fp/fix", json={}).json()["detail"] == "Choose which line to keep."
        assert client.post("/c/issues/fp/fix", json={"keep": "z"}).status_code == 422
        assert client.post("/c/issues/fp/fix", json={"keep": "a"}).json() == {"success": True}
        assert w.text("d2") == f"FAQ\n{REFUND_A}" and indexed[0][1] == "d2" and rechecked == [T]


class TestGatherAndDocuments:
    def test_legacy_unsorted_file_is_editable(self, monkeypatch):
        db = FakeSupabase()
        db.add("knowledge_documents", id="old", tenant_id=T, name="old.docx", status="indexed", sorted_at=None, full_text=None)
        db.add("knowledge_chunks", tenant_id=T, document_id="old", chunk_index=1, content="Refunds in 7 days.")
        db.add("knowledge_chunks", tenant_id=T, document_id="old", chunk_index=0, content="Delivery in 5 days.")
        db.add("knowledge_documents", id="new", tenant_id=T, name="new.docx", status="indexed", sorted_at=None,
               full_text="Open daily.")
        db.add("knowledge_documents", id="other", tenant_id="t2", name="x.docx", status="indexed", full_text="Not mine.")
        docs = {d["id"]: d for d in consistency._documents(db, T)}
        assert set(docs) == {"old", "new"}
        assert docs["old"]["text"] == "Delivery in 5 days.\nRefunds in 7 days." and docs["old"]["editable"] is True
        assert docs["new"]["text"] == "Open daily." and docs["new"]["editable"] is True

        issue = {"id": "k", "kind": "other", "where": "knowledge", "quote": "Refunds in 7 days.", "proposed": "Refunds in 7 days or less.",
                 "editable": True, "document_id": "old"}
        saved = {}
        monkeypatch.setattr(consistency, "load_report", lambda t: {"issues": [issue], "dismissed": []})
        monkeypatch.setattr(consistency, "_save_report", lambda t, r: saved.update(r))
        monkeypatch.setattr(consistency, "gather", lambda d, t: _src())
        consistency.apply_fix(db, T, "k", user_id="u1", is_owner=False)
        assert next(r for r in db.rows("knowledge_documents") if r["id"] == "old")["full_text"] == "Delivery in 5 days.\nRefunds in 7 days or less."
        assert saved["issues"] == []

    def test_gather_adds_situations_phone_and_hours_for_this_tenant_only(self, monkeypatch):
        from app.services import business_details, intake

        db = FakeSupabase()
        db.add("ai_teach_items", id="s1", tenant_id=T, kind="answer", prompt="asks price", reply="Say ₹6,999.")
        db.add("ai_teach_items", id="s2", tenant_id=T, kind="reply", prompt="old teach", reply="x")
        db.add("ai_teach_items", id="s3", tenant_id="t2", kind="answer", prompt="other", reply="y")
        db.add("app_settings", tenant_id=T, key="open_hours", value='{"hours": {"0": [["10:00", "18:00"]]}}')
        monkeypatch.setattr(consistency, "get_setting", lambda key, fallback=None, tenant_id=None: "ABOUT US\nx")
        monkeypatch.setattr(consistency, "get_handover_line", lambda tenant_id: "")
        monkeypatch.setattr(intake, "get_intake_config", lambda tenant_id, db=None: {})
        monkeypatch.setattr(business_details, "get_business_details", lambda tenant_id, db=None: {"phone": PHONE})
        src = consistency.gather(db, T)
        assert src["situations"] == [{"id": "s1", "when": "asks price", "do": "Say ₹6,999."}]
        assert src["phone"] == PHONE and src["hours_cfg"]["set"] is True and src["hours"] == "Mon, 10 AM–6 PM"

    def test_a_changed_phone_or_situation_makes_the_report_stale(self):
        assert consistency.fingerprint(_src()) != consistency.fingerprint(_src(phone="+91 90000 00000"))
        assert consistency.fingerprint(_src()) != consistency.fingerprint(_src(situations=[_card("s1", "a", "b")]))
        assert consistency.fingerprint(_src()) != consistency.fingerprint(_src(hours_cfg={"set": False, "hours": {}}))


class TestRunCheck:
    def _install(self, monkeypatch, src, answer=None, report=None):
        state = {"report": report or {"dismissed": []}, "calls": 0}

        async def fake_llm(system, user, **kw):
            state["calls"] += 1
            if isinstance(answer, Exception):
                raise answer
            return answer or {"issues": [], "pairs": []}

        monkeypatch.setattr(consistency, "gather", lambda db, tenant_id: src)
        monkeypatch.setattr(consistency, "load_report", lambda tenant_id: state["report"])
        monkeypatch.setattr(consistency, "_save_report", lambda tenant_id, r: state.update(report=r))
        monkeypatch.setattr(consistency, "llm_json", fake_llm)
        return state

    def test_one_ai_call_returns_pairs_and_single_issues_together(self, monkeypatch):
        answer = {"issues": [], "pairs": [{"a": _side("knowledge", "terms.docx", REFUND_A),
                                           "b": _side("knowledge", "faq.docx", REFUND_B), "topic": "Refund period"}]}
        state = self._install(monkeypatch, _pair_src() | {"description": PROFILE + "\nCall +91 90000 00000."}, answer)
        report = asyncio.run(consistency.run_check(object(), T))
        assert state["calls"] == 1
        assert sorted(i["kind"] for i in report["issues"]) == ["pair", "phone"]
        assert report["suggestions_complete"] is True        # a pair has no wording to wait for

    def test_the_model_pass_is_skipped_when_there_is_nothing_to_compare(self, monkeypatch):
        state = self._install(monkeypatch, _src())
        asyncio.run(consistency.run_check(object(), T))
        assert state["calls"] == 0

    def test_check_failure_never_raises_from_trigger(self, monkeypatch):
        from app.db import supabase

        state = self._install(monkeypatch, _pair_src(), RuntimeError("model down"))
        monkeypatch.setattr(supabase, "get_supabase", lambda: object())
        asyncio.run(consistency.run_check_safely(T))             # no exception
        assert state["calls"] == 1
        monkeypatch.setattr(consistency, "gather", lambda db, tenant_id: (_ for _ in ()).throw(RuntimeError("db down")))
        asyncio.run(consistency.run_check_safely(T))             # not even when the sources cannot be read

    def test_a_model_failure_keeps_the_plain_findings(self, monkeypatch):
        src = _pair_src() | {"description": PROFILE + "\nCall +91 90000 00000."}
        state = self._install(monkeypatch, src, RuntimeError("model down"))
        report = asyncio.run(consistency.run_check(object(), T))
        assert state["calls"] == 1
        assert [i["kind"] for i in report["issues"]] == ["phone"]
        assert state["report"]["suggestions_complete"] is False       # the next page open checks again

    def test_without_a_services_page_only_flagged_model_issues_are_kept(self, monkeypatch):
        src = _pair_src() | {"description": PROFILE + "\nCall +91 90000 00000."}
        answer = {"issues": [
            {"where": "knowledge", "document_name": "terms.docx", "quote": "Delivery: 5 days.", "topic": "guess", "proposed": ""},
            {"where": "description", "document_name": None, "quote": "Call +91 90000 00000.", "topic": "x", "proposed": ""},
        ]}
        self._install(monkeypatch, src, answer)
        report = asyncio.run(consistency.run_check(object(), T))
        assert [(i["kind"], i["quote"]) for i in report["issues"]] == [("phone", "Call +91 90000 00000.")]

    def test_with_a_services_page_the_model_may_report_what_the_code_did_not_flag(self, monkeypatch):
        src = _pair_src() | {"config": SELLING, "selling": True}
        answer = {"issues": [{"where": "knowledge", "document_name": "terms.docx", "quote": "Delivery: 5 days.",
                              "topic": "slow", "proposed": "Delivery: 5 days or less."}]}
        self._install(monkeypatch, src, answer)
        report = asyncio.run(consistency.run_check(object(), T))
        assert [i["quote"] for i in report["issues"]] == ["Delivery: 5 days."]

    def test_dismissed_stays_dismissed_after_rerun(self, monkeypatch):
        src = _pair_src() | {"description": PROFILE + "\nCall +91 90000 00000."}
        answer = {"pairs": [{"a": _side("knowledge", "terms.docx", REFUND_A), "b": _side("knowledge", "faq.docx", REFUND_B), "topic": "t"}]}
        state = self._install(monkeypatch, src, answer)
        first = asyncio.run(consistency.run_check(object(), T))
        ids = [i["id"] for i in first["issues"]]
        assert len(ids) == 2
        consistency.dismiss(T, ids[0])
        consistency.dismiss(T, ids[1])
        second = asyncio.run(consistency.run_check(object(), T))
        assert second["issues"] == [] and sorted(d["id"] for d in second["dismissed_issues"]) == sorted(ids)
        assert sorted(state["report"]["dismissed"]) == sorted(ids)
        assert consistency.visible(state["report"])["issues"] == []


class TestBulkAndSituationFixes:
    def _situation_issue(self):
        return {"id": "sit", "kind": "price", "where": "situation", "document_id": "s1", "document_name": "wants a refund",
                "editable": True, "quote": "Promise a refund after delivery.", "topic": "t", "truth": "x",
                "proposed": "Promise a refund only after checking with the team."}

    def test_a_plain_situation_issue_is_fixed_through_edit_card(self, monkeypatch):
        w = World(monkeypatch, [self._situation_issue()])
        consistency.apply_fix(w.db, T, "sit", user_id="u1", is_owner=False)
        card = next(r for r in w.db.rows("ai_teach_items") if r["id"] == "s1")
        assert card["reply"] == "Promise a refund only after checking with the team. Say sorry."
        assert any(v["kind"] == "situation" for v in w.db.rows("knowledge_versions"))

    def test_a_missing_card_is_a_404_not_a_crash(self, monkeypatch):
        w = World(monkeypatch, [{**self._situation_issue(), "document_id": "gone"}])
        with pytest.raises(consistency.FixError) as e:
            consistency.apply_fix(w.db, T, "sit", user_id="u1", is_owner=True)
        assert e.value.status == 404

    def test_another_tenants_card_is_never_edited(self, monkeypatch):
        w = World(monkeypatch, [self._situation_issue()])
        w.db.add("ai_teach_items", id="s9", tenant_id="t2", kind="answer", prompt="w", reply="Promise a refund after delivery.")
        w.report["issues"][0]["document_id"] = "s9"
        with pytest.raises(consistency.FixError):
            consistency.apply_fix(w.db, T, "sit", user_id="u1", is_owner=True)
        assert next(r for r in w.db.rows("ai_teach_items") if r["id"] == "s9")["reply"] == "Promise a refund after delivery."

    def test_bulk_fix_skips_pick_issues_and_fixes_situations_and_legacy_files(self, monkeypatch):
        w = World(monkeypatch, [FILE_PAIR, self._situation_issue()])
        result = consistency.apply_fixes(w.db, T, ["fp", "sit"], "c1", user_id="u1", is_owner=False)
        assert result["applied"] == ["sit"] and result["failed"] == []
        assert result["skipped"] == [{"id": "fp", "reason": "Choose which line to keep.", "code": "needs_choice"}]
        card = next(r for r in w.db.rows("ai_teach_items") if r["id"] == "s1")
        assert card["reply"] == "Promise a refund only after checking with the team. Say sorry."
        assert [i["id"] for i in w.report["issues"]] == ["fp"]

    def test_bulk_and_single_agree_on_a_situation_fix(self, monkeypatch):
        single = World(monkeypatch, [self._situation_issue()])
        consistency.apply_fix(single.db, T, "sit", user_id="u1", is_owner=True)
        batch = World(monkeypatch, [self._situation_issue()])
        assert consistency.apply_fixes(batch.db, T, ["sit"], "c1", user_id="u1", is_owner=True)["applied"] == ["sit"]
        assert [r["reply"] for r in batch.db.rows("ai_teach_items")] == [r["reply"] for r in single.db.rows("ai_teach_items")]

    def test_bulk_owner_copy_matches_the_single_fix(self, monkeypatch):
        issue = {"id": "p", "kind": "other", "where": "description", "quote": "We refund within 3 days.", "proposed": "",
                 "editable": True, "document_id": None}
        w = World(monkeypatch, [issue])
        result = consistency.apply_fixes(w.db, T, ["p"], "c1", user_id="u1", is_owner=False)
        assert result["skipped"] == [{"id": "p", "reason": "Only an owner can change the Profile", "code": "owner_only"}]

    def test_dismiss_and_restore_work_on_a_pair(self, monkeypatch):
        w = World(monkeypatch, [FILE_PAIR])
        consistency.dismiss(T, "fp")
        shown = consistency.dismissed_issues(w.report)
        assert shown[0]["id"] == "fp" and shown[0]["a"]["quote"] == REFUND_A and shown[0]["b"]["quote"] == REFUND_B
        assert consistency.restore(T, ["fp"])["restored"] == ["fp"]
        assert consistency.visible(w.report)["issues"] == [FILE_PAIR]


class TestTriggers:
    """Saving the business phone or the open hours schedules a background check; it never blocks the save."""

    def _app(self, monkeypatch, router, module):
        db = FakeSupabase()
        checks = []

        async def fake_check(tenant_id):
            checks.append(tenant_id)

        monkeypatch.setattr(consistency, "run_check_safely", fake_check)
        monkeypatch.setattr(module, "get_supabase", lambda: db)
        from app.services import business_details

        monkeypatch.setattr(business_details, "get_supabase", lambda: db)
        app = FastAPI()
        app.include_router(router, prefix="/x")
        ctx = {"tenant_id": T, "role": "owner", "user_id": "u1", "caller_id": None, "permissions": []}
        app.dependency_overrides[get_tenant_and_role] = lambda: ctx
        return TestClient(app), checks

    def test_saving_open_hours_schedules_a_check(self, monkeypatch):
        from app.routes import reply_settings

        client, checks = self._app(monkeypatch, reply_settings.router, reply_settings)
        assert client.put("/x/open-hours", json={"hours": {}}).status_code == 422
        assert checks == []                                           # a refused save checks nothing
        assert client.put("/x/open-hours", json={"hours": {"0": [["10:00", "18:00"]]}}).status_code == 200
        assert checks == [T]

    def test_saving_business_details_schedules_a_check(self, monkeypatch):
        from app.routes import business_details

        client, checks = self._app(monkeypatch, business_details.router, business_details)
        assert client.put("/x", json={"legal_name": "Shree Silks"}).status_code == 200
        assert checks == []                                           # nothing the checker compares changed
        assert client.put("/x", json={"phone": "+91 90473 70380"}).status_code == 200
        assert checks == [T]
        assert client.put("/x", json={"phone": "+91 90473 70380"}).status_code == 200
        assert checks == [T]                                          # saved again unchanged: no second check


class TestHoursFalsePositives:
    @pytest.mark.parametrize("line", [
        "Delivery takes 5 to 7 days.", "We reply in 5-7 working days.", "Packages are 2 to 3 hours long.",
        "Founded 12-11-2026.", "Pay 10 to 20% extra.",
        # Words that only start like a day name or hold one inside (reviewer 2026-12-07).
        "Monthly plans for 2 to 3 members.",
        "Wedding packages for 2 to 3 events.",
        "Friendly staff, 2 to 3 on every shift.",
        "100% satisfaction for 2 to 3 customers.",
        "Groups of 2 to 3 people are welcome.",
        "Sunrise batches of 2 to 3 people.",
    ])
    def test_a_number_range_that_is_not_opening_hours_is_not_flagged(self, line):
        assert consistency.hours_issues(_src(description=line)) == []

    @pytest.mark.parametrize("line", [
        "Mon 9 to 5.", "Tues 9 to 5.", "Wednesday 9 to 5.", "Thur 9 to 5.", "Fri 9 to 5.", "Sat 9 to 5.", "Sun 9 to 5.",
        "Weekdays 9 to 5.", "Weekends 9 to 5.", "Daily 9 to 5.", "Open every day 9 to 5.", "Timings 9 to 5.", "Hours 9 to 5.",
    ])
    def test_whole_day_names_and_hours_words_still_count(self, line):
        assert len(consistency.hours_issues(_src(description=line))) == 1

    def test_a_proposal_is_written_only_for_an_explicit_time_range(self):
        explicit = consistency.hours_issues(_src(description="We are open 9am-5pm."))[0]
        assert explicit["proposed"] == "We are open 10 AM–6 PM."
        bare = consistency.hours_issues(_src(description="We are open Mon-Sat 9 to 5."))[0]
        assert bare["proposed"] is None                     # unsure it is a time range: the client edits

    def test_an_hours_issue_never_holds_the_report_open_for_wording(self, monkeypatch):
        state = TestRunCheck()._install(monkeypatch, _src(description="We are open Mon-Sat 9 to 5."))
        report = asyncio.run(consistency.run_check(object(), T))
        assert [i["kind"] for i in report["issues"]] == ["hours"] and report["suggestions_complete"] is True
        assert state["calls"] == 0


class TestDismissalsOutliveTheModel:
    """A dismissal is its own stored set: a run where the model leaves a pair out must not drop it."""

    def _runs(self, monkeypatch, src=None):
        pair = {"a": _side("knowledge", "terms.docx", REFUND_A), "b": _side("knowledge", "faq.docx", REFUND_B), "topic": "t"}
        answers = {"now": {"pairs": [pair]}}
        state = TestRunCheck()._install(monkeypatch, src or _pair_src())

        async def fake_llm(system, user, **kw):
            return answers["now"]

        monkeypatch.setattr(consistency, "llm_json", fake_llm)
        return state, answers, pair

    def test_dismissed_pair_stays_dismissed_when_the_model_omits_it_then_returns_it(self, monkeypatch):
        state, answers, pair = self._runs(monkeypatch)
        first = asyncio.run(consistency.run_check(object(), T))
        pair_id = first["issues"][0]["id"]
        consistency.dismiss(T, pair_id)
        answers["now"] = {"pairs": []}                                   # the model misses it this time
        second = asyncio.run(consistency.run_check(object(), T))
        assert second["issues"] == [] and [d["id"] for d in second["dismissed_issues"]] == [pair_id]
        assert state["report"]["dismissed"] == [pair_id]
        assert second["dismissed_issues"][0]["a"]["quote"] == REFUND_A    # still listed under "Dismissed"
        answers["now"] = {"pairs": [pair]}
        third = asyncio.run(consistency.run_check(object(), T))
        assert third["issues"] == [] and state["report"]["dismissed"] == [pair_id]
        assert consistency.visible(state["report"])["issues"] == []

    def test_a_failed_model_run_keeps_the_dismissal_too(self, monkeypatch):
        state, answers, pair = self._runs(monkeypatch)
        pair_id = asyncio.run(consistency.run_check(object(), T))["issues"][0]["id"]
        consistency.dismiss(T, pair_id)

        async def broken(*a, **k):
            raise RuntimeError("model down")

        monkeypatch.setattr(consistency, "llm_json", broken)
        asyncio.run(consistency.run_check(object(), T))
        assert state["report"]["dismissed"] == [pair_id]

    def test_restore_after_an_omitted_run_brings_it_back(self, monkeypatch):
        state, answers, pair = self._runs(monkeypatch)
        pair_id = asyncio.run(consistency.run_check(object(), T))["issues"][0]["id"]
        consistency.dismiss(T, pair_id)
        answers["now"] = {"pairs": []}
        asyncio.run(consistency.run_check(object(), T))
        assert consistency.restore(T, [pair_id])["restored"] == [pair_id]
        assert [i["id"] for i in consistency.visible(state["report"])["issues"]] == [pair_id]

    def test_the_dismissal_is_dropped_once_the_text_that_held_the_quote_is_gone(self, monkeypatch):
        state, answers, pair = self._runs(monkeypatch)
        pair_id = asyncio.run(consistency.run_check(object(), T))["issues"][0]["id"]
        consistency.dismiss(T, pair_id)
        answers["now"] = {"pairs": []}
        gone = _pair_src()
        gone["documents"] = [_doc("d1", "terms.docx", "Delivery: 5 days."), gone["documents"][1]]
        monkeypatch.setattr(consistency, "gather", lambda db, tenant_id: gone)
        asyncio.run(consistency.run_check(object(), T))
        assert state["report"]["dismissed"] == [] and state["report"]["issues"] == []

    def test_a_dismissed_issue_without_wording_does_not_hold_the_report_open(self, monkeypatch):
        state = TestRunCheck()._install(monkeypatch, _src(description="Call +91 90000 00000."))
        first = asyncio.run(consistency.run_check(object(), T))
        consistency.dismiss(T, first["issues"][0]["id"])
        state["report"]["issues"][0]["proposed"] = None
        again = asyncio.run(consistency.run_check(object(), T))
        assert again["suggestions_complete"] is True


class TestHoursRewriteNeedsAnOpeningWord:
    """Round 2: only a line about opening times is flagged, and only a line with an opening word
    (not just a day name) gets a rewrite. A class time or a pickup time is never touched."""

    @pytest.mark.parametrize("line", ["Yoga class 7am-8am.", "Pickup at 10:30am to 11am", "Appointments 11:30 to 12:30."])
    def test_an_explicit_time_without_an_hours_word_is_not_flagged(self, line):
        assert consistency.hours_issues(_src(description=line)) == []

    @pytest.mark.parametrize("line", ["Yoga class every Monday 7am-8am.", "Daily 9am to 6pm sessions"])
    def test_a_day_word_flags_but_proposes_nothing(self, line):
        issues = consistency.hours_issues(_src(description=line))
        assert len(issues) == 1 and issues[0]["proposed"] is None

    @pytest.mark.parametrize("line,expected", [
        ("We are open 9am to 6pm.", "We are open 10 AM–6 PM."),
        ("Working hours: 10am-7pm", "Working hours: 10 AM–6 PM"),
        ("Available 9am-5pm.", "Available 10 AM–6 PM."),
    ])
    def test_an_opening_word_flags_and_proposes(self, line, expected):
        issues = consistency.hours_issues(_src(description=line))
        assert len(issues) == 1 and issues[0]["proposed"] == expected

    def test_working_hours_and_available_with_a_time_count_but_the_words_alone_do_not(self):
        # Round 3: "working" only inside working hours/time(s); "available" only beside an explicit time.
        assert len(consistency.hours_issues(_src(description="Working hours 10am-7pm"))) == 1
        assert len(consistency.hours_issues(_src(description="Working times 9 to 5."))) == 1
        assert len(consistency.hours_issues(_src(description="Available 9am to 9pm"))) == 1
        assert consistency.hours_issues(_src(description="Available 9 to 5.")) == []      # bare range: not hours
        assert consistency.hours_issues(_src(description="Working 9 to 5.")) == []
        assert consistency.hours_issues(_src(description="We reply in 5-7 working days.")) == []

    def test_the_gate_is_per_sentence_not_per_paragraph(self):
        text = "Yoga class 7am-8am. We are open daily."
        assert consistency.hours_issues(_src(description=text)) == []


class TestHoursStrayFullStop:
    def _proposed(self, description):
        issues = consistency.hours_issues(_src(description=description))
        assert len(issues) == 1
        return issues[0]["proposed"]

    def test_a_full_stop_inside_the_sentence_is_not_kept(self):
        proposed = self._proposed("Open 9am-5 p.m. daily")
        assert proposed == "Open 10 AM–6 PM daily"

    def test_a_full_stop_that_ends_the_text_is_kept(self):
        assert self._proposed("Open 9am-5 p.m.") == "Open 10 AM–6 PM."

    def test_a_full_stop_before_a_new_sentence_is_kept(self):
        description = "Open 9am-5 p.m. Closed Sundays."
        issue = consistency.hours_issues(_src(description=description))[0]
        assert issue["quote"] == "Open 9am-5 p.m."
        assert consistency._replace_line(description, issue["quote"], issue["proposed"]) == "Open 10 AM–6 PM. Closed Sundays."

    def test_the_inside_the_sentence_case_survives_being_applied(self):
        description = "We are open 9am-5 p.m. daily and closed on holidays."
        issue = consistency.hours_issues(_src(description=description))[0]
        assert consistency._replace_line(description, issue["quote"], issue["proposed"]) == \
            "We are open 10 AM–6 PM daily and closed on holidays."


class TestPeopleAndWorkingWords:
    @pytest.mark.parametrize("line", [
        "We are working with 2 to 3 people.", "Available for 2 to 3 guests.", "Batches of 10 to 12 students.",
        "Open to 2 to 3 members only.", "Seats for 2 to 3 persons, 4 to 5 kids, 6 to 8 children, 10 to 12 pax.",
        "We are working 9am to 6pm.",                      # "working" alone is not an hours word: no flag
    ])
    def test_a_people_count_or_a_lone_working_is_not_hours(self, line):
        assert consistency.hours_issues(_src(description=line)) == []

    def test_working_hours_and_available_with_a_time_flag_and_propose(self):
        working = consistency.hours_issues(_src(description="Working hours 10am-7pm"))[0]
        assert working["proposed"] == "Working hours 10 AM–6 PM"
        available = consistency.hours_issues(_src(description="Available 9am to 9pm"))[0]
        assert available["proposed"] == "Available 10 AM–6 PM"


class TestMergedQuoteKeepsSourceSpacing:
    def test_the_merged_quote_is_the_original_slice(self):
        text = "Hello. Open 9am-5 p.m.  daily. Call us."
        issue = consistency.hours_issues(_src(description=text))[0]
        assert issue["quote"] == "Open 9am-5 p.m.  daily." and issue["quote"] in text

    def test_the_fix_applies_when_the_source_has_a_double_space(self, monkeypatch):
        text = "Hello. Open 9am-5 p.m.  daily. Call us."
        issue = {**consistency.hours_issues(_src(description=text))[0], "id": "h1"}
        saved, writes = {}, []
        monkeypatch.setattr(consistency, "load_report", lambda t: {"issues": [issue], "dismissed": []})
        monkeypatch.setattr(consistency, "_save_report", lambda t, r: saved.update(r))
        monkeypatch.setattr(consistency, "gather", lambda d, t: _src(description=text))
        monkeypatch.setattr(kv, "current_description", lambda t: text)
        monkeypatch.setattr(kv, "save_description", lambda db, t, new, reason, user: writes.append(new))
        consistency.apply_fix(object(), T, "h1", user_id="u1", is_owner=True)
        assert writes == ["Hello. Open 10 AM–6 PM daily. Call us."]     # _replace_line squeezes double spaces; the fix applies
        assert saved["issues"] == []


class TestRangeKeepsItsMeridiem:
    """Round 4: the units check after a range ("5 to 7 days", "2 to 3 guests") must never make the second
    clock give back its am/pm (or minutes): the span would end mid-clock and the rewrite would read "PMpm"."""

    @pytest.mark.parametrize("line,expected", [
        ("Open 9am-5pm guests welcome.", "Open 10 AM–6 PM guests welcome."),
        ("Open 9am to 5pm students only.", "Open 10 AM–6 PM students only."),
    ])
    def test_a_time_followed_by_a_people_word_is_rewritten_whole(self, line, expected):
        issues = consistency.hours_issues(_src(description=line))
        assert len(issues) == 1 and issues[0]["proposed"] == expected

    def test_a_time_followed_by_an_older_unit_never_leaves_its_meridiem_behind(self):
        for issue in consistency.hours_issues(_src(description="Open 9am-5pm days a week")):
            assert "pmpm" not in (issue["proposed"] or "").lower()

    # Every hours line the guard tests use: no proposal may glue a new meridiem onto a leftover one.
    _HOURS_LINES = [
        "We are open Mon-Sat 9 to 5.", "Open Mon-Sat, 9am-5pm.", "Hours: 9:30 am to 7 pm daily.", "Mon-Sat 9 to 5",
        "We are open 9am-5pm.", "We are open 9am to 6pm.", "Working hours: 10am-7pm", "Available 9am-5pm.",
        "Working hours 10am-7pm", "Available 9am to 9pm", "Working times 9 to 5.", "Yoga class every Monday 7am-8am.",
        "Daily 9am to 6pm sessions", "Open 9am-5 p.m. daily", "Open 9am-5 p.m.", "Open 9am-5 p.m. Closed Sundays.",
        "We are open 9am-5 p.m. daily and closed on holidays.", "Hello. Open 9am-5 p.m.  daily. Call us.",
        "Open 9am-5pm guests welcome.", "Open 9am to 5pm students only.", "Open 9am-5pm days a week",
        "Open 9:30am-5:30pm guests welcome.", "Open 9 a.m. to 5 p.m. members only.", "Open 9am-5 pm kids welcome.",
        "Open 9 to 11 amazing deals daily", "Open 2 to 3 amenities daily", "Open 9 to 5 pmt daily",
        "Open 9am-5pm daily", "Open 9 a.m. to 5 p.m. daily", "Open 9am-5pm.",
        "Open 9am-5pmx daily", "Open 9am-5pmish", "Open 9am-5pmIST daily", "Open 9am-5pmsharp.",
    ]

    @pytest.mark.parametrize("line", _HOURS_LINES)
    def test_no_proposal_doubles_a_meridiem(self, line):
        for issue in consistency.hours_issues(_src(description=line)):
            low = (issue["proposed"] or "").lower()
            assert not any(bad in low for bad in ("pmpm", "amam", "pmam", "ampm")), (line, issue["proposed"])
            # Round 5: a new AM/PM is never glued onto the rest of a word ("PMazing", "PMenities").
            assert not re.search(r"[AP]M[A-Za-z]", issue["proposed"] or ""), (line, issue["proposed"])


class TestMeridiemEndsTheWord:
    """Round 5: am/pm (a.m./p.m.) counts only when the letters end the word: "11 amazing", "3 amenities",
    "5 pmt" are not times of day."""

    @pytest.mark.parametrize("line", ["Open 9 to 11 amazing deals daily", "Open 2 to 3 amenities daily"])
    def test_a_word_starting_with_am_or_pm_is_not_a_meridiem(self, line):
        for issue in consistency.hours_issues(_src(description=line)):
            proposed = issue["proposed"] or ""
            assert not re.search(r"[AP]M[A-Za-z]", proposed), proposed

    @pytest.mark.parametrize("line,expected", [
        ("Open 9am-5pm daily", "Open 10 AM–6 PM daily"),
        ("Open 9 a.m. to 5 p.m. daily", "Open 10 AM–6 PM daily"),
        ("Open 9am-5pm.", "Open 10 AM–6 PM."),
    ])
    def test_a_real_meridiem_still_flags_with_a_clean_proposal(self, line, expected):
        issues = consistency.hours_issues(_src(description=line))
        assert len(issues) == 1 and issues[0]["proposed"] == expected

    @pytest.mark.parametrize("line", ["Open 9am-6pm/10am-2pm Sunday", "Open 9am-5pm-7pm"])
    def test_a_range_glued_to_another_number_is_left_alone(self, line):
        # A missed line is acceptable; a corrupt rewrite is not.
        assert consistency.hours_issues(_src(description=line)) == []


class TestNoRewriteGluesOntoTheNextWord:
    """Round 6: the invariant is enforced on the output. "5pmx" is not a meridiem, so the span ends at "5"
    and a rewrite would read "6 PMpmx": the line is still flagged, but no rewrite is proposed."""

    @pytest.mark.parametrize("line", ["Open 9am-5pmx daily", "Open 9am-5pmish", "Open 9am-5pmIST daily", "Open 9am-5pmsharp."])
    def test_a_span_glued_to_a_word_is_flagged_without_a_rewrite(self, line):
        issues = consistency.hours_issues(_src(description=line))
        assert len(issues) == 1 and issues[0]["proposed"] is None

    @pytest.mark.parametrize("line,expected", [
        ("Open 9am-5pm daily", "Open 10 AM–6 PM daily"),
        ("Open 9 a.m. to 5 p.m. daily", "Open 10 AM–6 PM daily"),
        ("Open 9am-5pm.", "Open 10 AM–6 PM."),
        ("Open 9am-5pm guests welcome.", "Open 10 AM–6 PM guests welcome."),
        ("Working hours 10am-7pm", "Working hours 10 AM–6 PM"),
    ])
    def test_a_clean_span_keeps_its_rewrite(self, line, expected):
        issues = consistency.hours_issues(_src(description=line))
        assert len(issues) == 1 and issues[0]["proposed"] == expected


class TestPhoneFlagOnlyThroughTheReport:
    def test_model_rewrite_is_never_attached_to_a_phone_issue(self):
        phone = consistency.phone_issues(_src(description="Pay via UPI 9876543210@ybl."))
        model = [{**phone[0], "proposed": "Pay via UPI 90473 70380@ybl."}]
        merged = consistency.merge(phone, model)
        assert len(merged) == 1 and merged[0]["proposed"] is None

    def test_a_phone_issue_does_not_make_the_report_incomplete(self):
        phone = consistency.phone_issues(_src(description="Call us on 9876543210"))[0]
        assert consistency._needs_wording(phone) is False


class TestProfileFixKeepsTheWordCap:
    """A one-click fix must not push the Profile past HARD_WORD_LIMIT (three-drawers final review,
    2026-12-07). A fix that does not make an over-cap Profile longer still goes through."""

    NEAR_CAP = " ".join(["word"] * 995) + "\nWe refund within 3 days."
    LONG_FIX = "We refund within three working days after the delivery reaches you, counted from the delivery date."

    def _issue(self, proposed):
        return {"id": "p", "kind": "other", "where": "description", "quote": "We refund within 3 days.",
                "proposed": proposed, "editable": True, "document_id": None}

    def test_single_fix_that_crosses_the_cap_is_refused(self, monkeypatch):
        w = World(monkeypatch, [self._issue(self.LONG_FIX)])
        w.description = self.NEAR_CAP
        with pytest.raises(consistency.FixError) as e:
            consistency.apply_fix(w.db, T, "p", user_id="u1", is_owner=True)
        assert e.value.status == 422 and "1,000" in str(e.value)
        assert w.profile_saves == []

    def test_bulk_fix_that_crosses_the_cap_is_skipped(self, monkeypatch):
        w = World(monkeypatch, [self._issue(self.LONG_FIX)])
        w.description = self.NEAR_CAP
        result = consistency.apply_fixes(w.db, T, ["p"], "c1", user_id="u1", is_owner=True)
        assert result["applied"] == [] and result["skipped"][0]["code"] == "too_long"
        assert w.profile_saves == []

    def test_a_fix_that_does_not_lengthen_an_over_cap_profile_still_applies(self, monkeypatch):
        w = World(monkeypatch, [self._issue("We refund within a week.")])
        w.description = " ".join(["word"] * 1100) + "\nWe refund within 3 days."
        consistency.apply_fix(w.db, T, "p", user_id="u1", is_owner=True)
        assert w.profile_saves and w.profile_saves[0].endswith("We refund within a week.")
