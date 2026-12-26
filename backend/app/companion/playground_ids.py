"""Ids of Playground test setups. Import-free, so any module can use these without a cycle.

A test setup is a saved settings row under a separate agent id, so a test reply reads and writes its
own memories and spending. Id: pgt_<character uuid, no dashes>_<16 random hex>_<side>.
"""

TEST_AGENT_PREFIX = "pgt_"
SIDES = ("s", "a", "b")
TEST_PERSON_MARK = ":pg:"
_HEX = frozenset("0123456789abcdef")


def _hex(text: str, size: int) -> bool:
    return len(text) == size and set(text) <= _HEX


def _parts(test_agent_id) -> tuple[str, str, str] | None:
    """(character uuid without dashes, random hex, side), or None when it is not a test agent id."""
    if not isinstance(test_agent_id, str) or not test_agent_id.startswith(TEST_AGENT_PREFIX):
        return None
    parts = test_agent_id[len(TEST_AGENT_PREFIX):].split("_")
    if len(parts) != 3 or not _hex(parts[0], 32) or not _hex(parts[1], 16) or parts[2] not in SIDES:
        return None
    return parts[0], parts[1], parts[2]


def is_test_agent_id(test_agent_id) -> bool:
    return _parts(test_agent_id) is not None


def test_agent_prefix(character_id: str) -> str:
    """The start of every test agent id of one character."""
    return f"{TEST_AGENT_PREFIX}{str(character_id).replace('-', '').lower()}_"


def character_of(test_agent_id) -> str | None:
    """The character id (with dashes) a test agent id belongs to."""
    parts = _parts(test_agent_id)
    if parts is None:
        return None
    h = parts[0]
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def test_agent_id(character_id: str, session: str, side: str) -> str:
    built = f"{test_agent_prefix(character_id)}{session}_{side}"
    if not is_test_agent_id(built):
        raise ValueError("not a test agent id")
    return built


test_agent_prefix.__test__ = test_agent_id.__test__ = False   # helpers, not tests


def side_of(agent_id: str) -> tuple[str, str] | None:
    """(session hex, side) of a test agent id."""
    parts = _parts(agent_id)
    return None if parts is None else (parts[1], parts[2])


def is_test_person(external_id) -> bool:
    """The person a test setup talks to ("owner-test:<login>:pg:<session>:<side>:<character>")."""
    return isinstance(external_id, str) and external_id.startswith("owner-test:") and TEST_PERSON_MARK in external_id
