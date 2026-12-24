"""scripts/feature_map.py keeps .agents/context/feature-map.md honest.

Each test builds a tiny fake repo in tmp_path and hands the checker its file list, the way `git ls-files`
would. The last test runs the checker on the real repo, so a stale map also fails the backend tests.
"""
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("feature_map", ROOT / "scripts" / "feature_map.py")
fm = importlib.util.module_from_spec(_spec)
sys.modules["feature_map"] = fm
_spec.loader.exec_module(fm)

MAIN_PY = '''
from app.routes import upload, tags
from app.routes.calls import public_router as calls_public_router
app.include_router(upload.router, prefix="/api/v1/upload", tags=["upload"])
app.include_router(
    tags.router, prefix="/api/v1/broadcast-tags", tags=["broadcast-tags"]
)
app.include_router(calls_public_router, prefix="/api/v1/calls", tags=["calls"])
'''

MODULES_TS = '''
export const OPERATOR_MODULES = [
  { key: "reach", label: "Reach (outbound)", navKeys: ["outbound-leads"] },
  { key: "calling", label: "Calling", navKeys: ["calling"] },
];
'''

TASKS_PY = '''
@queue_app.periodic(cron="* * * * *", periodic_id="scheduled-broadcasts")
async def scheduled_broadcasts(timestamp: int): ...

@queue_app.periodic(
    cron="*/5 * * * *", periodic_id='missed-call-sweep')
async def missed_call_sweep(timestamp: int): ...
'''

MAP = '''# Feature map

### Reach (Broadcasts)
Module: reach
Also called: broadcast, outbound leads
Does: send a template to many people
Pages: frontend/app/dashboard/outbound-leads/
Routers: backend/app/routes/upload.py, backend/app/routes/tags.py
Core code: backend/app/services/broadcast_executor.py (sends in pages)
Timers: scheduled-broadcasts (every minute)
<!-- generated:start -->
<!-- generated:end -->

### Unmapped
Modules: calling
Pages: frontend/app/dashboard/calling/
Routers: backend/app/routes/calls.py
Timers: missed-call-sweep
'''

FILES = {
    "backend/app/main.py": MAIN_PY,
    "frontend/lib/operatorModules.ts": MODULES_TS,
    ".agents/context/feature-map.md": MAP,
    "frontend/app/dashboard/outbound-leads/page.tsx": "export default function P() {}",
    "frontend/app/dashboard/outbound-leads/history/page.tsx": "export default function P() {}",
    "frontend/app/dashboard/outbound-leads/history/count.test.ts": "test('x', () => {})",
    "frontend/app/dashboard/calling/page.tsx": "export default function P() {}",
    "backend/app/routes/__init__.py": "",
    "backend/app/routes/upload.py": 'db.table("scheduled_broadcasts").select("*")\nfrom app.services import broadcast_executor',
    "backend/app/routes/tags.py": "sb.table( 'broadcast_tags' ).insert(row)",
    "backend/app/routes/calls.py": 'db.table("calls")',
    "backend/app/services/broadcast_executor.py": 'db.table("broadcast_recipients")\nx.table(name)',
    "backend/tests/test_broadcast_executor_paging.py": "from app.services import broadcast_executor",
    "backend/tests/test_upload_parse.py": "from app.routes.upload import router",
    "backend/tests/test_calls.py": "import app.routes.calls",
    "backend/app/queue/tasks.py": TASKS_PY,
}


def make_repo(tmp_path, overrides=None, drop=()):
    files = dict(FILES)
    files.update(overrides or {})
    for name in drop:
        files.pop(name)
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return sorted(files)


def written(tmp_path, overrides=None, drop=()):
    """A fake repo whose generated lines are already filled in."""
    files = make_repo(tmp_path, overrides, drop)
    fm.write_map(tmp_path, files)
    return files


def test_api_prefixes_follow_imports_and_aliases():
    prefixes = fm.api_prefixes(MAIN_PY)
    assert prefixes["backend/app/routes/upload.py"] == ["/api/v1/upload"]
    assert prefixes["backend/app/routes/tags.py"] == ["/api/v1/broadcast-tags"]
    assert prefixes["backend/app/routes/calls.py"] == ["/api/v1/calls"]


def test_write_fills_api_tables_and_tests(tmp_path):
    written(tmp_path)
    text = (tmp_path / ".agents/context/feature-map.md").read_text(encoding="utf-8")
    block = text.split("<!-- generated:start -->")[1].split("<!-- generated:end -->")[0]
    assert "API: /api/v1/broadcast-tags, /api/v1/upload" in block
    assert "Tables: broadcast_recipients, broadcast_tags, scheduled_broadcasts" in block
    assert "backend/tests/test_broadcast_executor_paging.py" in block
    assert "backend/tests/test_upload_parse.py" in block
    assert "frontend/app/dashboard/outbound-leads/history/count.test.ts" in block
    assert "test_calls.py" not in block  # calls.py belongs to Unmapped, not Reach


def test_a_correct_map_passes(tmp_path):
    files = written(tmp_path)
    assert fm.run_check(tmp_path, files) == []


def test_a_path_that_is_gone_fails(tmp_path):
    files = written(tmp_path)
    files.remove("backend/app/services/broadcast_executor.py")
    (tmp_path / "backend/app/services/broadcast_executor.py").unlink()
    errors = fm.run_check(tmp_path, files)
    assert any("backend/app/services/broadcast_executor.py" in e and "Reach" in e for e in errors)


def test_a_page_with_no_feature_fails(tmp_path):
    files = written(tmp_path, {"frontend/app/dashboard/staff-attendance/page.tsx": "x"})
    errors = fm.run_check(tmp_path, files)
    assert any("frontend/app/dashboard/staff-attendance/page.tsx" in e for e in errors)


def test_a_page_outside_the_dashboard_with_no_feature_fails(tmp_path):
    files = written(tmp_path, {"frontend/app/operator/(console)/clients/page.tsx": "x"})
    errors = fm.run_check(tmp_path, files)
    assert any("frontend/app/operator/(console)/clients/page.tsx" in e for e in errors)


def test_claiming_the_whole_app_is_refused(tmp_path):
    files = written(tmp_path, {".agents/context/feature-map.md": MAP.replace(
        "Pages: frontend/app/dashboard/calling/", "Pages: frontend/app/")})
    errors = fm.run_check(tmp_path, files)
    assert any("whole" in e and "frontend/app/" in e for e in errors)


def test_a_router_with_no_feature_fails(tmp_path):
    files = written(tmp_path, {"backend/app/routes/staff_attendance.py": "x"})
    errors = fm.run_check(tmp_path, files)
    assert any("backend/app/routes/staff_attendance.py" in e for e in errors)


def test_stale_generated_lines_fail_until_written(tmp_path):
    files = written(tmp_path)
    (tmp_path / "backend/app/routes/upload.py").write_text('db.table("leads")', encoding="utf-8")
    errors = fm.run_check(tmp_path, files)
    assert any("Reach" in e and "--write" in e for e in errors)
    fm.write_map(tmp_path, files)
    assert fm.run_check(tmp_path, files) == []


def test_a_module_with_no_block_fails(tmp_path):
    modules = MODULES_TS.replace("];", '  { key: "bookings", label: "Bookings", navKeys: ["bookings"] },\n];')
    files = written(tmp_path, {"frontend/lib/operatorModules.ts": modules})
    errors = fm.run_check(tmp_path, files)
    assert any("bookings" in e for e in errors)


def test_an_unknown_module_key_fails(tmp_path):
    files = written(tmp_path, {".agents/context/feature-map.md": MAP.replace("Module: reach", "Module: rech")})
    errors = fm.run_check(tmp_path, files)
    assert any("rech" in e for e in errors)


def test_claiming_the_whole_dashboard_is_refused(tmp_path):
    files = written(tmp_path, {".agents/context/feature-map.md": MAP.replace(
        "Pages: frontend/app/dashboard/calling/", "Pages: frontend/app/dashboard/")})
    errors = fm.run_check(tmp_path, files)
    assert any("whole" in e and "frontend/app/dashboard/" in e for e in errors)


def test_a_line_over_200_characters_fails(tmp_path):
    long_line = "Does: " + "x" * 200
    files = written(tmp_path, {".agents/context/feature-map.md": MAP.replace(
        "Does: send a template to many people", long_line)})
    errors = fm.run_check(tmp_path, files)
    assert any("200" in e for e in errors)


def test_route_groups_in_brackets_stay_part_of_the_path():
    assert fm.items("frontend/app/operator/(console)/clients/ (the client list), frontend/app/(auth)/") == [
        "frontend/app/operator/(console)/clients/", "frontend/app/(auth)/"]


def test_timer_ids_are_read_from_the_queue_file():
    assert fm.timer_ids(TASKS_PY) == ["scheduled-broadcasts", "missed-call-sweep"]


def test_a_timer_with_no_feature_fails(tmp_path):
    files = written(tmp_path, {"backend/app/queue/tasks.py": TASKS_PY +
                               '@queue_app.periodic(cron="0 3 * * *", periodic_id="night-clean-up")\n'})
    errors = fm.run_check(tmp_path, files)
    assert any("night-clean-up" in e and "no feature" in e for e in errors)


def test_a_timer_the_code_no_longer_has_fails(tmp_path):
    files = written(tmp_path, {".agents/context/feature-map.md": MAP.replace(
        "Timers: scheduled-broadcasts (every minute)", "Timers: scheduled-broadcasts, old-sweep")})
    errors = fm.run_check(tmp_path, files)
    assert any("old-sweep" in e and "backend/app/queue/tasks.py" in e for e in errors)


def test_continuation_lines_are_checked_too(tmp_path):
    files = written(tmp_path, {".agents/context/feature-map.md": MAP.replace(
        "Routers: backend/app/routes/upload.py, backend/app/routes/tags.py",
        "Routers: backend/app/routes/upload.py,\n  backend/app/routes/tags.py, backend/app/routes/gone.py")})
    errors = fm.run_check(tmp_path, files)
    assert any("backend/app/routes/gone.py" in e for e in errors)


def test_the_real_map_is_current():
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    files = [f for f in out.stdout.decode("utf-8").split("\0") if f]
    if not (ROOT / ".agents/context/feature-map.md").exists():
        pytest.skip("no feature-map.md yet")
    assert fm.run_check(ROOT, files) == []
