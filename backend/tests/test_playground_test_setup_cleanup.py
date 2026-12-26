"""Test setups in the clean-up jobs: they stay listed, so their memories age out and "forget me" finds them,
but the chat clean-up skips them (their chats sit under the real character's id)."""
from datetime import datetime, timedelta, timezone

from app.companion import playground_ids, release_b_bootstrap
from app.companion.release_b_engines import retention

REAL = "11111111-2222-3333-4444-555555555555"
TEST = playground_ids.test_agent_id(REAL, "0123456789abcdef", "a")


def test_the_chat_clean_up_deletes_for_real_characters_only(monkeypatch):
    monkeypatch.setattr(release_b_bootstrap, "is_production", lambda: True)
    monkeypatch.setattr(release_b_bootstrap, "_chat_db", lambda: object())
    monkeypatch.setenv("ANRIL_RELEASE_B_CHAT_DELETION", "on")
    asked = []
    monkeypatch.setattr(retention, "delete_old_chat", lambda db, tenant, agent, cutoff: asked.append(agent) or 3)
    delete = release_b_bootstrap._chat_deleter()
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    assert delete("tenant-a", REAL, cutoff) == 3
    assert delete("tenant-a", TEST, cutoff) == 0
    assert asked == [REAL]
