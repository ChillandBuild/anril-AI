"""Bulk Calls, migration 361: the small rules shared by the routes, the dispatcher and the webhooks.
What a pressed key means, which per-person values are safe to keep, and where "this month" starts."""
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.voice_campaign_common import (  # noqa: E402
    clean_contact_values, clean_key_actions, key_action, month_start_utc,
)

MENU = {"on_interested": "connect", "key_actions": {"2": "callback", "9": "stop"}}


@pytest.mark.parametrize("digits,meaning", [
    ("1", "connect"), (" 1 ", "connect"), ("2", "callback"), ("9", "stop"), ("5", None), ("", None), (None, None),
    ("12", None),   # two keys are not a key
])
def test_what_a_key_means_on_a_campaign_with_a_menu(digits, meaning):
    assert key_action(MENU, digits) == meaning


def test_key_1_follows_the_campaigns_own_choice_and_other_keys_mean_nothing_by_default():
    assert key_action({"on_interested": "callback"}, "1") == "callback"
    assert key_action({"on_interested": "callback"}, "2") is None
    assert key_action(None, "1") == "callback" and key_action({}, "9") is None


def test_key_actions_can_never_change_key_1_and_drop_anything_odd():
    raw = {"1": "stop", "2": "callback", "9": "stop", "x": "callback", "22": "stop", "3": "explode", 4: "stop"}
    assert clean_key_actions(raw) == {"2": "callback", "9": "stop"}
    assert key_action({"on_interested": "connect", "key_actions": {"1": "stop"}}, "1") == "connect"
    for nothing in (None, {}, [], "x", {"1": "stop"}):
        assert clean_key_actions(nothing) is None


def test_contact_values_keep_five_plain_pairs_and_never_our_own_tags():
    raw = {"city": " Madurai ", "amount due": "1200", "vc_row": "x", "vc_leg": "b", "empty": "  ",
           "amount": 1200, "flag": True, "nested": {"a": 1}, "long": "z" * 300}
    assert clean_contact_values(raw) == {"city": "Madurai", "amount": "1200", "long": "z" * 100}
    six = {f"k{i}": str(i) for i in range(6)}
    assert len(clean_contact_values(six)) == 5
    for nothing in (None, {}, [], "x", {"bad key": "1"}):
        assert clean_contact_values(nothing) is None


def test_the_month_starts_at_midnight_india_time():
    assert month_start_utc(datetime(2026, 12, 1, 12, 30, tzinfo=timezone.utc)) == "2026-11-30T18:30:00+00:00"
    # 20:00 UTC on 30 Nov is already 1 Dec, 01:30, in India
    assert month_start_utc(datetime(2026, 11, 30, 20, 0, tzinfo=timezone.utc)) == "2026-11-30T18:30:00+00:00"
