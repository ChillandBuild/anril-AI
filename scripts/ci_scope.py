"""Which test jobs does this push need? Used by .github/workflows/ci.yml.

    python3 scripts/ci_scope.py <commit that passed CI> [<older one> ...]

Prints backend=true|false and frontend=true|false. Changes are counted from the newest given commit that
is in this history, not from the previous push: a cancelled or failed run is tested again by the next
push, whatever that push touches. When nothing given fits, every job runs.
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CI_FILE = ".github/workflows/ci.yml"
BACKEND_DIRS = ("backend/", "sdk/", "scripts/")
SHARED_NAMES = {"page.tsx", "layout.tsx", "loading.tsx", "error.tsx", "index.ts", "index.tsx", "route.ts"}


def _named_in(path: str, text: str) -> bool:
    """Is this file named in the text? A name many folders share counts only together with its folder."""
    file = Path(path)
    if file.name not in SHARED_NAMES:
        return file.name in text
    return re.search(rf"{re.escape(file.parent.name)}\W{{1,6}}{re.escape(file.name)}", text) is not None


def scope(files: list[str] | None, backend_tests: str) -> dict[str, bool]:
    """Some backend tests read website files, so a file any backend test names also runs the backend job."""
    if files is None or CI_FILE in files:
        return {"backend": True, "frontend": True}
    return {
        "backend": any(f.startswith(BACKEND_DIRS) or _named_in(f, backend_tests) for f in files),
        "frontend": any(f.startswith("frontend/") for f in files),
    }


def changed_files(repo: Path, passed: list[str]) -> list[str] | None:
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)

    for sha in passed:
        if git("merge-base", "--is-ancestor", sha, "HEAD").returncode == 0:
            diff = git("diff", "--name-only", "--no-renames", "-z", sha, "HEAD")
            return [f for f in diff.stdout.split("\0") if f] if diff.returncode == 0 else None
    return None


if __name__ == "__main__":
    files = changed_files(ROOT, sys.argv[1:])
    # test_ci_scope.py only names files as examples; counting it would run the backend job for every page.tsx.
    tests = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "backend/tests").rglob("*.py")
                      if p.name != "test_ci_scope.py")
    print(f"{'unknown' if files is None else len(files)} changed files", file=sys.stderr)
    for job, needed in scope(files, tests).items():
        print(f"{job}={'true' if needed else 'false'}")
