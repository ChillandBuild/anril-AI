"""Staff Attendance's five WhatsApp templates are sent to Meta only from Templates > Set up templates (user, 22 Dec 2026):
switching attendance on, and the daily job, submit nothing. No Postgres needed here."""
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import BackgroundTasks

from app.routes import staff_attendance as routes
from app.services import staff_attendance, template_setup as ts
from app.staff_attendance import clock, db, jobs, templates
from tests.fake_supabase import FakeSupabase

T = "tenant-1"
OFF = {f: False for f in ts.FEATURE_LABELS}
KEYS = ["attendance_welcome", "attendance_leave_request", "attendance_leave_update", "attendance_alert", "attendance_summary"]
VAR = re.compile(r"\{\{\d+\}\}")


def _mine():
    return [e for e in ts.entries() if e.feature == "staff_attendance"]


def _submit(sent, made=None):
    made = made or AsyncMock(return_value={})
    return made, [
        patch("app.routes.templates.create_template_record", made), patch.object(ts, "features_on", return_value=OFF),
        patch("app.config_dynamic.get_setting", return_value=None), patch.object(staff_attendance, "templates_sent", sent),
    ]


def test_meta_gets_enough_words_for_the_blanks():
    """Meta refused attendance_summary on 22 Dec: 8 words around 4 blanks ("too many variables for its length").
    It took leave_request: 12 words, 5 blanks. So: more than two words for each blank."""
    for name, spec in templates.SPECS.items():
        words = re.findall(r"[^\W\d_]+(?:'\w+)?", VAR.sub(" ", spec["body"]))
        assert len(words) > 2 * len(VAR.findall(spec["body"])), name


def test_the_five_are_on_the_setup_page_with_the_words_attendance_sends():
    assert [e.key for e in _mine()] == KEYS
    assert {e.name for e in _mine()} == set(templates.SPECS)
    assert all(e.spec is templates.SPECS[e.name] for e in _mine())


def test_they_are_needed_only_while_attendance_is_on():
    def overview(on):
        with patch.object(ts, "features_on", return_value={**OFF, "staff_attendance": on}), \
             patch("app.config_dynamic.get_setting", return_value=None):
            return ts.overview(FakeSupabase(), T)
    assert overview(True)["todo"] == 5 and overview(False)["todo"] == 0
    assert "Staff Attendance" in overview(False)["off"]


def test_the_feature_follows_the_operators_switch():
    for on in (True, False):
        with patch.object(staff_attendance, "get_config", return_value={"enabled": on, "phone_number_id": "PN"}):
            assert ts.features_on(FakeSupabase(), T)["staff_attendance"] is on


@pytest.mark.asyncio
async def test_submit_sends_the_buttons_and_tells_attendance():
    sent = MagicMock()
    made, patches = _submit(sent)
    with patches[0], patches[1], patches[2], patches[3]:
        out = await ts.submit(FakeSupabase(), T, [{"key": "attendance_welcome"}, {"key": "attendance_summary"}])
    assert all(r["ok"] for r in out["results"]), out["results"]
    payload = made.await_args_list[0].args[0]
    assert (payload.name, payload.language, payload.category) == ("staff_welcome", "en", "UTILITY")
    assert [b.text for b in payload.buttons] == ["I agree", "Language"]
    sent.assert_called_once_with(T, ["staff_welcome", "attendance_summary"])


@pytest.mark.asyncio
async def test_attendance_not_reachable_does_not_undo_a_submit():
    _, patches = _submit(MagicMock(side_effect=RuntimeError("no database")))
    with patches[0], patches[1], patches[2], patches[3]:
        out = await ts.submit(FakeSupabase(), T, [{"key": "attendance_alert"}])
    assert out["results"] == [{"key": "attendance_alert", "ok": True, "status": "PENDING"}]


def test_the_summarys_words_stay_short_enough_for_the_names_that_fill_it():
    for e in _mine():
        assert ts.check_edits(e, None, None, None)["body"] == e.spec["body"]
        with pytest.raises(ts.SetupError):
            ts.check_edits(e, e.spec["body"] + " more words" * 40, None, None)
    longest = templates.WORDS_MAX
    params = jobs.summary_params("ABC Company", "Mon 23/11 morning", "Divya 09:55 AM · " * 200, "https://x.test/a")
    assert longest + sum(len(p) for p in params) <= jobs.SUMMARY_MAX
    assert params[2].endswith("…")


def test_what_staff_consent_to_cannot_be_reworded():
    with pytest.raises(ts.SetupError, match="can't be changed"):
        ts.check_edits(ts.entry("attendance_welcome"), "Welcome {{1}}! {{2}} uses this for attendance. Tap I agree.", None, None)


def test_switching_on_sends_nothing_to_meta():
    tasks = BackgroundTasks()
    on = {"enabled": True, "phone_number_id": "PN", "company_id": 1}
    payload = routes.StaffAttendancePayload(enabled=True, phone_number_id="PN")
    with patch.object(routes, "_tenant", return_value={"id": T, "name": "Asha", "status": "active"}), \
         patch.object(routes, "record_audit_event"), patch.object(routes, "get_supabase"), \
         patch.object(staff_attendance, "get_config", return_value={"enabled": False, "phone_number_id": None}), \
         patch.object(staff_attendance, "switch_on", return_value=on), \
         patch.object(templates, "_call") as meta:
        kwargs = {"background_tasks": tasks} if "background_tasks" in routes.update_switch.__annotations__ else {}
        assert routes.update_switch(T, payload, _admin={"user_id": "a"}, **kwargs)["enabled"] is True
    assert tasks.tasks == [] and not meta.called


def test_the_daily_check_only_reads_from_meta():
    asked = []

    def call(company, method, url, **kwargs):
        asked.append(method)
        return True, {"data": []}
    company = {"id": 1, "tenant_id": T, "status": "active", "templates_status": "{}"}
    with patch.object(db, "kv_claim", return_value=True), patch.object(db, "companies", return_value=[company]), \
         patch.object(db, "company_by_id", return_value=company), patch.object(db, "set_templates_check"), \
         patch.object(templates, "get_setting", return_value="waba"), patch.object(templates, "_call", call):
        templates.daily(clock.unix_at("2027-05-04", "00:01"))
    assert asked == ["GET"]


@pytest.mark.asyncio
async def test_one_whatsapp_already_has_says_what_to_do():
    from app.services.meta_cloud import TemplateContentExistsError
    sent = MagicMock()
    _, patches = _submit(sent, AsyncMock(side_effect=TemplateContentExistsError(status_code=409, detail="exists")))
    with patches[0], patches[1], patches[2], patches[3]:
        out = await ts.submit(FakeSupabase(), T, [{"key": "attendance_alert"}])
    assert not out["results"][0]["ok"] and "Press Sync" in out["results"][0]["problem"]
    assert not sent.called


def test_sending_again_clears_the_old_rejection():
    company = {"id": 1, "templates_status": '{"leave_request": "REJECTED", "leave_update": "REJECTED"}',
               "templates_reasons": '{"leave_request": "Too long", "leave_update": "Spam"}'}
    with patch.object(db, "company_by_tenant", return_value=company), patch.object(db, "set_templates_status") as save:
        templates.sent(T, ["leave_request"])
    save.assert_called_once_with(1, {"leave_request": "PENDING", "leave_update": "REJECTED"}, {"leave_update": "Spam"})
