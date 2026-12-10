"""Every Meta error a send or a delivery receipt can return reads as plain words, everywhere a reason is shown:
the Sent page, follow-ups, nudges (send_reasons.explain), the broadcast failed CSV (upload._csv_reason),
and the frontend copy (frontend/lib/metaErrorText.ts) used by the Auto-messages list and the chat tooltip.

Codes from Meta's Cloud API error-codes page, read 2026-12-10.
"""
import re
from pathlib import Path

import pytest

from app.services.send_reasons import META_CODE_TEXT, UNKNOWN, explain

REPO = Path(__file__).resolve().parents[2]

# code -> kind. New in this change; the 26 codes known before keep their words and kinds.
NEW_CODES = {
    "0": "other", "3": "other", "131005": "other",
    "1": "retry", "2": "retry", "4": "retry", "80007": "retry",
    "131057": "retry", "2494100": "retry", "132069": "retry", "131066": "retry",
    "130403": "stopped",
    "33": "other", "368": "other", "130497": "other", "131037": "other", "131045": "other",
    "131008": "other", "131009": "other", "135000": "other", "132068": "other",
    "132007": "template", "132015": "template", "132016": "template", "132018": "template",
    "131063": "template", "131064": "template",
}


@pytest.mark.parametrize("code,kind", sorted(NEW_CODES.items()))
def test_every_send_code_has_plain_words(code, kind):
    info = explain(f'{{"error": {{"code": {code}, "message": "raw meta words"}}}}')
    assert info["code"] == code
    assert info["kind"] == kind
    assert not info["text"].startswith(UNKNOWN)
    assert "raw meta words" not in info["text"]


def test_132018_reads_like_132000():
    # v23+ returns 132018 where older versions said 132000 for bad template values.
    assert explain("(#132018) Template validation error")["text"] == META_CODE_TEXT["132000"]


def test_131066_reads_as_held_back():
    info = explain('{"error": {"code": 131066, "message": "Message was not delivered"}}')
    assert info["kind"] == "retry"
    assert "held" in info["text"].lower()


def test_existing_sentences_unchanged():
    assert META_CODE_TEXT["131026"] == "WhatsApp couldn't deliver to this number. Check that it is on WhatsApp."
    assert META_CODE_TEXT["131047"] == (
        "More than 24 hours since their last message, so WhatsApp needs an approved template")


BROADCAST_SLUGS = [
    "test_template_only", "ecosystem_cap", "re_engagement_required", "recipient_not_allowed", "undeliverable",
    "number_not_registered", "token_invalid", "permission_denied", "bad_request", "invalid_number",
    "recipient_not_found", "rate_limit", "template_paused", "template_rejected", "template_params_invalid",
    "message_not_sent", "user_blocked", "session_expired", "unsupported_message", "api_error",
    "opt_in_source_missing", "negative_reply_excluded", "delivery_failed",
]


@pytest.mark.parametrize("slug", BROADCAST_SLUGS)
def test_every_broadcast_short_code_has_plain_words(slug):
    from app.routes.upload import _csv_reason

    text = _csv_reason(slug, "")
    assert text and "_" not in text
    assert text != slug


def test_failed_csv_reason_prefers_meta_code():
    from app.routes.upload import _csv_reason

    assert _csv_reason("delivery_failed", "(#131026) Message undeliverable") == META_CODE_TEXT["131026"]
    assert _csv_reason("api_error", "(#132018) Template validation error") == META_CODE_TEXT["132018"]
    # A code we don't know falls back to the short code's words, not "(code 999)".
    assert "999" not in _csv_reason("api_error", "(#999) Something odd")


def test_failed_csv_writes_reason_column():
    from app.routes.upload import FAILED_CSV_COLUMNS

    assert FAILED_CSV_COLUMNS[:3] == ["phone", "name", "reason"]
    assert "fail_reason" in FAILED_CSV_COLUMNS and "fail_detail" in FAILED_CSV_COLUMNS


def test_meta_error_detail_keeps_code():
    from app.routes.upload import _meta_error_detail

    raw = '{"error": {"code": 131047, "message": "Re-engagement message"}}'
    assert _meta_error_detail(raw) == "(#131047) Re-engagement message"
    assert _meta_error_detail('{"error": {"code": 100, "message": "(#100) Invalid parameter"}}') == "(#100) Invalid parameter"


def test_frontend_map_matches_backend():
    source = (REPO / "frontend" / "lib" / "metaErrorText.ts").read_text(encoding="utf-8")
    frontend = dict(re.findall(r'^\s*"(\d+)":\s*"([^"]*)",?\s*$', source, flags=re.M))
    assert frontend == META_CODE_TEXT


def test_scheduled_broadcast_detail_keeps_code():
    # Scheduled broadcasts (broadcast_executor) write fail_detail too: the CSV needs the code there as well.
    from app.services.broadcast_executor import _meta_error_detail

    assert _meta_error_detail('{"error": {"code": 131047, "message": "Re-engagement message"}}') == (
        "(#131047) Re-engagement message")
