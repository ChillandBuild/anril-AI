"""v9.2 wave 2: "remind me when it is approved" on a template. One bell to the owner(s) when Meta approves it,
then the flag clears so a second sync cannot repeat it. Nothing is ever sent to customers."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_supabase import FakeSupabase  # noqa: E402

from app.routes import templates  # noqa: E402

T = "t1"


def _seed(remind: bool) -> FakeSupabase:
    db = FakeSupabase()
    db.add("message_templates", id="tpl-1", tenant_id=T, name="spring_carousel", status="PENDING",
           meta_template_id="m1", remind_on_approval=remind, approved_at=None)
    db.add("tenant_users", tenant_id=T, user_id="owner-1", role="owner")
    return db


def _event(db, event: str) -> None:
    templates.apply_template_change(
        db, "message_template_status_update", {"message_template_id": "m1", "event": event}, tenant_id=T
    )


def test_create_payload_defaults_to_no_reminder():
    assert templates.CreateTemplate.model_fields["remind_on_approval"].default is False


def test_no_flag_means_no_bell():
    db = _seed(False)
    with patch("app.services.notify.notify_user") as bell:
        _event(db, "APPROVED")
    bell.assert_not_called()


def test_flag_and_approved_rings_once_and_clears_flag():
    db = _seed(True)
    with patch("app.services.notify.notify_user") as bell:
        _event(db, "APPROVED")
    bell.assert_called_once()
    args, kwargs = bell.call_args
    assert args[0] == T and args[1] == "owner-1"
    assert 'Your carousel "spring_carousel" is approved. Send it now.' in args[4]
    assert kwargs["push_url"] == "/dashboard/outbound-leads?template=spring_carousel"
    assert db.rows("message_templates")[0]["remind_on_approval"] is False


def test_second_approved_sync_does_not_ring_again():
    db = _seed(True)
    with patch("app.services.notify.notify_user") as bell:
        _event(db, "APPROVED")
        _event(db, "APPROVED")
    assert bell.call_count == 1


def test_rejected_rings_nothing():
    db = _seed(True)
    with patch("app.services.notify.notify_user") as bell:
        _event(db, "REJECTED")
    bell.assert_not_called()
