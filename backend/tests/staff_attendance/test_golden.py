"""The kept sample of the first version's recorded calls (3 per function, tests/staff_attendance/golden/) gives the same
answers, messages and tables here. The whole recording: python -m tests.staff_attendance.golden with GOLDEN_DIR set."""
import pytest

from tests.staff_attendance import golden, pgtest

pytestmark = pytest.mark.skipif(not pgtest.available(), reason="needs a Postgres on this computer")


def test_the_sample_replays_the_same(capsys):
    assert golden.main([]) == 0, "\n".join(line for line in capsys.readouterr().out.splitlines()
                                            if not line.startswith(("same", "left out")))
