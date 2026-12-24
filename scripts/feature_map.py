"""Keep .agents/context/feature-map.md honest.

    python3 scripts/feature_map.py            # same as --check
    python3 scripts/feature_map.py --check    # fail if the map no longer matches the code
    python3 scripts/feature_map.py --write    # refill the generated lines (API, Tables, Tests)

The map is one block per feature (`### Name`, then `Field: value` lines). People write the fields that say
where a feature lives; this script fills the lines between the generated markers and fails a commit when:
  - a path the map names no longer exists,
  - a page under frontend/app/ or a router file belongs to no block (new work goes in a block or under ### Unmapped),
  - a module key in frontend/lib/operatorModules.ts has no block, or a block names a key that isn't there,
  - a timer (periodic_id) in backend/app/queue/tasks.py is in no block's Timers, or Timers names one that's gone,
  - the generated lines are out of date, or a line is over 200 characters (the grep recipe cuts there).

It reads files as text and never imports or starts the app. Files come from `git ls-files`, so another
session's untracked files neither count nor block. Plain standard-library Python, so it runs in the git hook.
"""
from __future__ import annotations

import functools
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAP_FILE = ".agents/context/feature-map.md"
MAIN_PY = "backend/app/main.py"
MODULES_TS = "frontend/lib/operatorModules.ts"
TASKS_PY = "backend/app/queue/tasks.py"  # every periodic_id here must be in some block's Timers
APP = "frontend/app/"  # every page.tsx under here must belong to a block
TOO_WIDE = (APP, "frontend/app/dashboard/", "frontend/app/operator/")  # claiming these whole would hide new pages
ROUTES = "backend/app/routes/"
START, END = "<!-- generated:start -->", "<!-- generated:end -->"
UNMAPPED = "Unmapped"
MAX_LINE = 200
WRAP = 180

HAND_FIELDS = {"Module", "Also called", "Does", "Pages", "Menu", "Routers", "Also runs from", "Timers", "Core code",
               "Watch out"}
GENERATED_FIELDS = {"API", "Tables", "Tests"}
UNMAPPED_FIELDS = {"Modules", "Pages", "Routers", "Timers"}
PATH_FIELDS = ("Pages", "Menu", "Routers", "Also runs from", "Core code")
# .py files here feed Tables and Tests. Not "Also runs from": those are shared entry points (webhook.py, main.py,
# tasks.py) that hundreds of tests import, which would bury the feature's own tests.
CODE_FIELDS = ("Routers", "Core code")

FIELD_RE = re.compile(r"^([A-Z][A-Za-z ]*): (.*)$")
TABLE_RE = re.compile(r"""\.table\(\s*["']([A-Za-z0-9_]+)["']""")
TEST_NAME_RE = re.compile(r"\.(test|spec)\.(ts|tsx|js|jsx)$")


class Block:
    def __init__(self, name: str, line: int):
        self.name = name
        self.line = line  # 1-based line of the ### heading
        self.fields: dict[str, str] = {}
        self.generated: list[str] | None = None  # lines between the markers, None when there are no markers


@functools.lru_cache(maxsize=None)
def read(root: Path, name: str) -> str:
    try:
        return (root / name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def parse(text: str) -> tuple[list[Block], list[str]]:
    blocks: list[Block] = []
    errors: list[str] = []
    current: Block | None = None
    last_field: str | None = None
    in_generated = False
    for number, line in enumerate(text.splitlines(), 1):
        if len(line) > MAX_LINE:
            errors.append(f"{MAP_FILE}:{number}: {len(line)} characters; keep lines to {MAX_LINE}")
        if line.startswith("### "):
            current, last_field, in_generated = Block(line[4:].strip(), number), None, False
            blocks.append(current)
            continue
        if current is None or not line.strip() or line.startswith("<!-- ") and line not in (START, END):
            continue
        if line == START:
            current.generated, in_generated = [], True
            continue
        if line == END:
            in_generated = False
            continue
        if in_generated:
            current.generated.append(line)
            continue
        if line.startswith("  ") and last_field:
            current.fields[last_field] += " " + line.strip()
            continue
        match = FIELD_RE.match(line)
        allowed = UNMAPPED_FIELDS if current.name == UNMAPPED else HAND_FIELDS
        if not match or match.group(1) not in allowed:
            errors.append(f"{MAP_FILE}:{number}: not a known 'Field: value' line in block {current.name!r}")
            continue
        last_field = match.group(1)
        current.fields[last_field] = match.group(2).strip()
    return blocks, errors


def items(value: str) -> list[str]:
    """`a/b.py (a note), c/d.ts` -> ['a/b.py', 'c/d.ts']. A note is a bracket after a space; a bracket inside a
    path, like Next.js route groups in frontend/app/(auth)/, stays part of the path."""
    value = re.sub(r"\s\([^)]*\)", "", value)
    return [part.split()[0].rstrip(".;:") for part in value.split(",") if part.strip()]


def api_prefixes(main_py: str) -> dict[str, list[str]]:
    """Router file -> the prefixes main.py mounts it at, following `import x as y` aliases."""
    module_of: dict[str, str] = {}
    for line in main_py.splitlines():
        if m := re.match(r"\s*from app\.routes import (.+)", line):
            for part in m.group(1).strip("() ").split(","):
                words = part.split()
                if words:
                    module_of[words[-1]] = words[0]
        elif m := re.match(r"\s*from app\.routes\.(\w+) import (.+)", line):
            for part in m.group(2).strip("() ").split(","):
                words = part.split()
                if words:
                    module_of[words[-1]] = m.group(1)
    found: dict[str, set[str]] = {}
    for call in re.finditer(r"include_router\(\s*([\w.]+)\s*,([^)]*)\)", main_py):
        prefix = re.search(r"""prefix\s*=\s*["']([^"']+)["']""", call.group(2))
        name = call.group(1).split(".")[0]
        if prefix and name in module_of:
            found.setdefault(f"{ROUTES}{module_of[name]}.py", set()).add(prefix.group(1))
    return {path: sorted(prefixes) for path, prefixes in found.items()}


def module_keys(modules_ts: str) -> list[str]:
    return re.findall(r"""\bkey:\s*["']([a-z0-9-]+)["']""", modules_ts)


def timer_ids(tasks_py: str) -> list[str]:
    return re.findall(r"""periodic_id\s*=\s*["']([A-Za-z0-9_-]+)["']""", tasks_py)


def wrap(label: str, values: list[str]) -> list[str]:
    lines, line = [], f"{label}:"
    for i, value in enumerate(values or ["(none found)"]):
        piece = value + ("," if i < len(values) - 1 else "")
        if len(line) + 1 + len(piece) > WRAP and line.strip() not in (f"{label}:", ""):
            lines.append(line)
            line = "  " + piece
        else:
            line += " " + piece
    return lines + [line]


def code_files(block: Block) -> list[str]:
    return sorted({p for f in CODE_FIELDS for p in items(block.fields.get(f, "")) if p.endswith(".py")})


def generate(root: Path, files: list[str], block: Block, prefixes: dict[str, list[str]]) -> list[str]:
    code = code_files(block)
    api = sorted({p for path in code for p in prefixes.get(path, [])})
    tables = sorted({t for path in code for t in TABLE_RE.findall(read(root, path))})
    patterns = []
    for path in code:
        if not path.startswith("backend/"):
            continue
        dotted = path[len("backend/"):-3].replace("/", ".")
        package, _, module = dotted.rpartition(".")
        # (cheap substring, exact pattern): the substring rules out most files before any regex runs.
        patterns.append((dotted, re.compile(rf"\b{re.escape(dotted)}\b")))
        patterns.append((module, re.compile(rf"^\s*from {re.escape(package)} import .*\b{re.escape(module)}\b", re.M)))
    # Name only the tests named after this feature's own files and importing them; widely shared code is
    # imported by hundreds. The name filter runs first because it is cheap.
    stems = {Path(p).stem for p in code if len(Path(p).stem) >= 4}
    named = [f for f in files if f.startswith("backend/tests/") and f.endswith(".py")
             and any(s in Path(f).stem for s in stems)
             and any(needle in read(root, f) and rx.search(read(root, f)) for needle, rx in patterns)]
    pages = [p.rstrip("/") + "/" for p in items(block.fields.get("Pages", ""))]
    named += [f for f in files if TEST_NAME_RE.search(f) and any(f.startswith(p) for p in pages)]
    # No count of the other importers: it would change with almost every new test and block commits for nothing.
    return wrap("API", api) + wrap("Tables", tables) + wrap("Tests", sorted(named))


def run_check(root: Path, files: list[str]) -> list[str]:
    read.cache_clear()  # the cache only saves re-reading the same test files once per block
    tracked = set(files)
    dirs = {str(Path(f).parent) + "/" for f in files} | {"/".join(f.split("/")[:i]) + "/"
                                                         for f in files for i in range(1, f.count("/") + 1)}
    blocks, errors = parse(read(root, MAP_FILE))
    if not blocks:
        return errors + [f"{MAP_FILE}: no ### blocks found"]
    prefixes = api_prefixes(read(root, MAIN_PY))
    keys = set(module_keys(read(root, MODULES_TS)))
    claimed_pages: list[str] = []
    claimed_routers: set[str] = set()
    used_keys: set[str] = set()
    claimed_timers: set[str] = set()

    for block in blocks:
        claimed_timers.update(items(block.fields.get("Timers", "")))
        for field in PATH_FIELDS:
            for path in items(block.fields.get(field, "")):
                if path not in tracked and path.rstrip("/") + "/" not in dirs:
                    errors.append(f"{block.name}: {field} names {path}, which is not in the repo")
        for path in items(block.fields.get("Pages", "")):
            if path.rstrip("/") + "/" in TOO_WIDE:
                errors.append(f"{block.name}: Pages claims the whole of {path.rstrip('/')}/; name its folders")
            claimed_pages.append(path if path.endswith(".tsx") else path.rstrip("/") + "/")
        claimed_routers.update(items(block.fields.get("Routers", "")))
        if block.name == UNMAPPED:
            used_keys.update(k.strip() for k in block.fields.get("Modules", "").split(",") if k.strip())
            continue
        key = block.fields.get("Module", "").strip()
        if key:
            used_keys.add(key)
            if key not in keys:
                errors.append(f"{block.name}: Module {key!r} is not a key in {MODULES_TS}")
        if block.generated is None or block.generated != generate(root, files, block, prefixes):
            errors.append(f"{block.name}: generated lines are out of date; run python3 scripts/feature_map.py --write "
                          f"and add {MAP_FILE} to the commit")

    for key in sorted(keys - used_keys):
        errors.append(f"module {key!r} in {MODULES_TS} has no block; add one or list it under ### Unmapped")
    for key in sorted(used_keys - keys):
        if key not in {b.fields.get("Module", "").strip() for b in blocks}:  # a bad Module: is reported above
            errors.append(f"Unmapped lists module {key!r}, which is not in {MODULES_TS}")
    for page in files:
        if page.startswith(APP) and page.endswith("/page.tsx") and not any(
                page == c or page.startswith(c) for c in claimed_pages):
            errors.append(f"{page} belongs to no feature; add its folder to a block's Pages or to ### Unmapped")
    for router in files:
        if (router.startswith(ROUTES) and router.endswith(".py") and "/" not in router[len(ROUTES):]
                and not router.endswith("__init__.py") and router not in claimed_routers):
            errors.append(f"{router} belongs to no feature; add it to a block's Routers or to ### Unmapped")
    timers = timer_ids(read(root, TASKS_PY))
    for timer in timers:
        if timer not in claimed_timers:
            errors.append(f"timer {timer!r} in {TASKS_PY} belongs to no feature; add it to a block's Timers "
                          f"or to ### Unmapped")
    for timer in sorted(claimed_timers - set(timers)):
        errors.append(f"Timers names {timer!r}, which is not a periodic_id in {TASKS_PY}")
    return errors


def write_map(root: Path, files: list[str]) -> bool:
    """Refill every block's generated lines, adding the markers where a block has none. True if it changed."""
    read.cache_clear()
    text = read(root, MAP_FILE)
    blocks, _ = parse(text)
    prefixes = api_prefixes(read(root, MAIN_PY))
    lines = text.splitlines()
    for block in reversed(blocks):  # bottom up, so earlier line numbers stay right
        if block.name == UNMAPPED:
            continue
        new = [START] + generate(root, files, block, prefixes) + [END]
        start = block.line  # index just after the heading
        end = next((i for i in range(start, len(lines)) if lines[i].startswith("### ")), len(lines))
        body = lines[start:end]
        if START in body and END in body:
            a, b = start + body.index(START), start + body.index(END)
            lines[a:b + 1] = new
        else:
            while end > start and not lines[end - 1].strip():
                end -= 1
            lines[end:end] = new
    new_text = "\n".join(lines) + "\n"
    if new_text != text:
        (root / MAP_FILE).write_text(new_text, encoding="utf-8")
        return True
    return False


def tracked_files(root: Path) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)
    return [f for f in out.stdout.decode("utf-8").split("\0") if f]


def main(argv: list[str]) -> int:
    files = tracked_files(ROOT)
    if "--write" in argv:
        print("feature map: generated lines updated" if write_map(ROOT, files) else "feature map: already current")
    errors = run_check(ROOT, files)
    for error in errors:
        print(f"feature map: {error}")
    if errors:
        print(f"feature map: {len(errors)} problem(s). See the top of scripts/feature_map.py for the rules.")
        return 1
    print("feature map: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
