"""The three Piopiy settings and PUBLIC_BASE_URL (our own address, glued into the key-press address
sent with every bulk call) are trimmed when the server starts.

Regression (1 Dec 2026): PIOPIY_TOKEN was pasted into Render with a line break at the end. The line
break went into the Authorization header, the request could not be sent, and the first trial call
was closed as "no answer" although no phone rang.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings  # noqa: E402

BASE = dict(supabase_url="https://x.supabase.co", supabase_service_key="service-key")
FIELDS = ["piopiy_token", "piopiy_app_id", "piopiy_webhook_secret", "public_base_url"]


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("pasted", ["value-123\n", "  value-123", "\tvalue-123 \r\n"])
def test_spaces_and_line_breaks_around_a_piopiy_setting_are_dropped(field, pasted):
    assert getattr(Settings(_env_file=None, **BASE, **{field: pasted}), field) == "value-123"


@pytest.mark.parametrize("field", FIELDS)
def test_a_piopiy_setting_read_from_the_environment_is_trimmed_too(field, monkeypatch):
    monkeypatch.setenv(field.upper(), "value-123\n")
    assert getattr(Settings(_env_file=None, **BASE), field) == "value-123"


@pytest.mark.parametrize("field", FIELDS)
def test_a_piopiy_setting_of_only_spaces_counts_as_not_set(field):
    assert getattr(Settings(_env_file=None, **BASE, **{field: " \n"}), field) is None


def test_an_unset_piopiy_setting_stays_unset(monkeypatch):
    for field in FIELDS:
        monkeypatch.delenv(field.upper(), raising=False)
    made = Settings(_env_file=None, **BASE)
    assert [getattr(made, field) for field in FIELDS] == [None] * len(FIELDS)
