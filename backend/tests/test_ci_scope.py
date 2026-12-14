"""scripts/ci_scope.py decides which test jobs a push needs (the repo is private: every job minute counts).

The rule must never skip a test that the push could break, so anything unclear runs everything.
"""
import importlib.util
import subprocess
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci_scope.py"
_spec = importlib.util.spec_from_file_location("ci_scope", _SCRIPT)
ci = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci)

# Stands in for the joined text of every backend test file.
TESTS = 'read_text(REPO / "frontend" / "lib" / "metaErrorText.ts")'


def _scope(*files):
    return ci.scope(list(files), TESTS)


def test_backend_change_runs_only_backend():
    assert _scope("backend/app/main.py") == {"backend": True, "frontend": False}


def test_frontend_change_runs_only_frontend():
    assert _scope("frontend/app/page.tsx") == {"backend": False, "frontend": True}


def test_frontend_file_a_backend_test_reads_runs_both():
    assert _scope("frontend/lib/metaErrorText.ts") == {"backend": True, "frontend": True}


def test_a_page_counts_only_when_its_folder_is_named_too():
    """Every screen is called page.tsx, so the bare name would run the backend job for all of them."""
    for named in ('"frontend/app/dashboard/outbound/page.tsx"', 'APP / "dashboard" / "outbound" / "page.tsx"'):
        assert ci.scope(["frontend/app/dashboard/outbound/page.tsx"], named)["backend"] is True
        assert ci.scope(["frontend/app/dashboard/billing/page.tsx"], named)["backend"] is False


def test_docs_change_runs_neither():
    assert _scope(".agents/decisions/log.md", "docs/otp-api.md") == {"backend": False, "frontend": False}


def test_folders_the_backend_tests_load_run_backend():
    for path in ("sdk/spec/vectors/a.json", "scripts/second_brain_close.py"):
        assert _scope(path) == {"backend": True, "frontend": False}


def test_workflow_change_runs_both():
    assert _scope(".github/workflows/ci.yml") == {"backend": True, "frontend": True}


def test_unknown_changes_run_both():
    assert ci.scope(None, TESTS) == {"backend": True, "frontend": True}


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo, path):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(path)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", path)
    return _git(repo, "rev-parse", "HEAD")


def test_changes_count_from_the_last_passed_commit_not_the_last_push(tmp_path):
    """Push 1 breaks the backend. Push 2 touches only the website: it must still test the backend,
    or the break would turn green without anyone fixing it."""
    _git(tmp_path, "init", "-q")
    passed = _commit(tmp_path, "README.md")
    _commit(tmp_path, "backend/app/main.py")
    _commit(tmp_path, "frontend/app/page.tsx")
    assert ci.changed_files(tmp_path, [passed]) == ["backend/app/main.py", "frontend/app/page.tsx"]


def test_a_moved_file_counts_in_both_places(tmp_path):
    _git(tmp_path, "init", "-q")
    passed = _commit(tmp_path, "backend/app/rules.txt")
    (tmp_path / "docs").mkdir()
    _git(tmp_path, "mv", "backend/app/rules.txt", "docs/rules.txt")
    _git(tmp_path, "commit", "-qm", "move")
    assert ci.changed_files(tmp_path, [passed]) == ["backend/app/rules.txt", "docs/rules.txt"]


def test_a_passed_commit_outside_this_history_is_not_used(tmp_path):
    _git(tmp_path, "init", "-q")
    passed = _commit(tmp_path, "README.md")
    _commit(tmp_path, "backend/app/main.py")
    assert ci.changed_files(tmp_path, ["0" * 40, passed]) == ["backend/app/main.py"]
    assert ci.changed_files(tmp_path, ["0" * 40]) is None
    assert ci.changed_files(tmp_path, []) is None
