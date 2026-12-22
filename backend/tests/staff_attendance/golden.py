"""Staff Attendance was first an app of its own (Node.js). While its 465 end-to-end checks ran, every call of its functions
was written down: the arguments, the database before and after, the clock, the WhatsApp messages sent and the answer.
This replays those calls on this package and compares all of it, so the rewrite is proven against what the old app did.

    python -m tests.staff_attendance.golden shifts            every recorded call of shifts.*
    python -m tests.staff_attendance.golden bot.handle -v     one function, with the first differences
    python -m tests.staff_attendance.golden --list            which functions are recorded, and whether they exist here

GOLDEN_DIR: a folder with steps.jsonl + blobs.jsonl (the full recording); default: the sample kept in the repo."""
import base64
import collections
import gzip
import importlib
import inspect
import io
import json
import math
import os
import re
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
FOLDER = Path(os.environ.get("GOLDEN_DIR") or HERE / "golden")

MODULE = {"time": "clock"}                 # old file name -> this package's
FUNCTION: dict[str, str] = {               # only where the snake_case of the old name is not the new one
    "dashboard.sendSalary": "excel.send_salary", "admin.today": "clock.today", "admin.excel": "excel.excel",
    "admin.monthlyXlsx": "excel.monthly_xlsx",
}
# bot.handle passed on "the last message went out", which nobody read; jobs.runJobs said "the jobs lease is still mine" (Anril's
# job queue runs one copy). What they sent and saved is compared.
NO_ANSWER = {"bot.handle", "jobs.runJobs"}
IGNORED_COLUMNS = {"created_at", "reviewed_at"}  # the old app took these from the real clock
# Known, wanted differences. "<function>" or "<function>#<step>": why
WANTED: dict[str, str] = {
    "time.prettyDistance#117": "no distance: the old app said 'null m' (never shown)", "time.prettyDistance#1471": "the same",
    "time.prettyDistance#1920": "the same", "time.prettyDistance#2909": "the same", "i18n.t#6739": "a key the old test put in itself",
    "plans.": "no plan limits in Anril (one plan without limits, manager 2026-12-06)",
    "admin.ctxFor": "access.Ctx", "admin.ctxFromCookie": "Anril's own sign-in", "admin.newApiKey": "Anril reads its own database",
    "admin.salaryMonthsCard": "HTML", "admin.isDay": "clock.is_day", "admin.payOk": "Ctx.pay_ok",
    "admin.teamFilter": "a list, not HTML", "admin.addUser": "no user names and passwords", "admin.changeOwnPassword": "no passwords",
    "admin.resetUserPassword": "no passwords", "admin.endUserSessions": "Anril's own sign-in", "admin.revoke": "Anril's own sign-in",
    "admin.pickBranch": "the page sends the office with each request", "admin.linkUserStaff#9087": "the log names the person, not a user name",
    "admin.addBranch#2826": "plan limit", "admin.addStaff#2792": "plan limit", "staffimport.check#6485": "plan limit",
    "bot.handle#6064": "plan name", "bot.handle#6145": "plan limit", "bot.handle#6280": "plan limit",
    "employer.handle#6063": "plan name", "employer.handle#6144": "plan limit", "employer.handle#6279": "plan limit",
    "employer.handle#6887": "12.0 for 12, the same place",
    "admin.addStaff#1063": "an API key, nobody signed in", "admin.addStaff#10442": "the same", "admin.addStaff#10444": "the same",
    "admin.addStaff#10447": "the same", "admin.removeStaff#10445": "the same",
    **{f"admin.addStaff#{n}": "the welcome is sent at once, not in the background" for n in (6083, 6744, 6782, 6845, 6848)},
    "admin.selfieBytes#555": "a photo that is not in this storage",
    "checkin.submit#7144": "two at the same moment; test_checkin.py",
    "welcome.send#6849": "the old import's own log line was recorded inside this step",
    **{f"staffimport.readFile#{n}": "a broken file is refused, not read as empty rows" for n in (10292, 10295, 10297, 10299)},
    "admin.addStaff#11383": "the old test made the database fail for this one call", "bot.handle#11339": "the same",
    "bot.handle#6888": "12.0 for 12, the same place", "staffimport.template": "a file", "roster.template": "a file",
    "staffimport.multipartFile": "FastAPI reads uploads", "staffview.cookieHeader": "a cookie", "staffview.home": "HTML",
    "staffview.openSession": "sealed text, not a cookie; test_staffview.py", "staffview.leaveLink": "Anril's address, a new random link",
    "staffview.selfie#8505": "a photo that is not in this storage",
    "jobs.summaryParams#11353": "cut shorter: leaves room for the client's own words; test_attendance_templates_setup.py",
    "jobs.trials": "Anril's own trials", "jobs.tick": "the job queue runs one copy at a time",
    "calendar.monthGrid": "data, not HTML", "calendar.dayDetail": "data, not HTML",
    "requests.decide#11069": "the old test replaced a database function for this one call",
    "jobs.prune#9250": "counted old login tries too", "jobs.prune#11378": "the same", "jobs.prune#12494": "the same",
    "notify.sellerAlert": "no seller in Anril", "netaddr.parse": "another shape inside; which texts are valid is the same",
    "officeqr.screenNow": "the QR picture is drawn by segno; tests/staff_attendance/test_officeqr.py", "staffview.fromCookie": "a cookie", "calendar.isDay": "clock.is_day", "calendar.isMonth": "clock.is_month",
}


def snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])([A-Z])", lambda m: "_" + m.group(1).lower(), name)


def _cells(xlsx: bytes) -> list:
    """An Excel file as its cells: text or number, bold, number format."""
    from openpyxl import load_workbook
    ws = load_workbook(io.BytesIO(xlsx)).worksheets[0]
    rows = [[["" if c.value is None else re.sub(r"http\S*?/selfie/", "SELFIE/", c.value) if isinstance(c.value, str) else c.value,
              bool(c.font.b), c.number_format] for c in row] for row in ws.iter_rows()]
    return [ws.title, str(ws.freeze_panes), *rows]


def _key(k: str) -> str:
    return snake(k) if re.fullmatch(r"[a-z]+[a-z0-9]*([A-Z][a-z0-9]*)+", k) else k


# ---------- old values -> ours ----------

def value(v):
    from app.staff_attendance import access, i18n
    if isinstance(v, list):
        return [value(x) for x in v]
    if not isinstance(v, dict):
        return v
    if "$undef" in v:
        return None
    if "$num" in v:
        return float(v["$num"].replace("Infinity", "inf"))
    if "$big" in v:
        return int(v["$big"])
    if "$buf" in v:
        return base64.b64decode(v["$buf"])
    if "$form" in v:
        return dict(v["$form"])
    if "$map" in v:
        return {_plain_key(k): value(x) for k, x in v["$map"]}
    if "$set" in v:
        return {value(x) for x in v["$set"]}
    if "$tr" in v:
        return i18n.of({"lang": v["$tr"]})
    if "$req" in v:
        return SimpleNamespace(**v["$req"])
    if "$ctx" in v:
        c = value(v["$ctx"])
        return access.Ctx(c.get("user") or {"role": "owner", "name": "Owner"}, c["company"], c.get("view"))  # an old check made one without
    if "phone_number_id" in v and "wa_token" in v:
        return _row("companies", v)
    if "pass_hash" in v:
        return _row("users", v)
    return {_key(k): value(x) for k, x in v.items() if x != {"$undef": 1} and x != {"$fn": 1}}


def _plain_key(k):
    return k if isinstance(k, (str, int, float)) else json.dumps(k)


def _row(table: str, row: dict) -> dict:
    """A row of the old tables as a row of ours (columns that are gone are left out)."""
    row = dict(row)
    if table == "companies":
        row["tenant_id"] = row.pop("anril_business_id", None) or f"company-{row['id']}"
    if table == "users":
        row["anril_user_id"] = row.pop("username", None)
    if table == "marks" and row.get("selfie_file"):  # a file on the old server's disk = a path in our bucket
        row["selfie_file"] = "/".join(re.split(r"[\\/]", row["selfie_file"])[-2:])
    return {k: v for k, v in row.items() if k in _columns(table) or k.endswith("_name")}


# ---------- the database ----------

_cols: dict[str, set] = {}
_admin = None


def _db():
    """A second connection, as the server's own user: loading rows must not mind the order of foreign keys."""
    global _admin
    if _admin is None:
        import psycopg

        from tests.staff_attendance import pgtest
        _admin = psycopg.connect(pgtest.start(), autocommit=True)
        _admin.execute("SET session_replication_role = replica")
    return _admin


def _columns(table: str) -> set:
    if not _cols:
        for t, c in _db().execute("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'attendance'").fetchall():
            _cols.setdefault(t, set()).add(c)
    return _cols.get(table, set())


class Recording:
    def __init__(self, folder: Path = FOLDER):
        def lines(name):
            plain = folder / name
            if plain.exists():
                with open(plain, encoding="utf-8") as f:
                    yield from f
            else:
                with gzip.open(folder / (name + ".gz"), "rt", encoding="utf-8") as f:
                    yield from f
        self.blobs = {}
        for line in lines("blobs.jsonl"):
            self.blobs[json.loads(line[1:line.index(",")])] = line
        self.steps = collections.defaultdict(list)
        for line in lines("steps.jsonl"):
            name = re.match(r'\{"i":\d+,"f":"([^"]+)"', line).group(1)
            self.steps[name].append(line)
        self.now: dict[str, str | None] = {}  # table -> the blob it holds

    def rows(self, h: str) -> list:
        return json.loads(self.blobs[h])[1]

    def load(self, state: dict) -> None:
        db = _db()
        for table in _tables():
            h = state.get(table)
            if self.now.get(table, "?") == h:
                continue
            db.execute(f"DELETE FROM attendance.{table}")
            data = [_row(table, r) for r in self.rows(h)] if h else []
            if data:
                names = ", ".join(sorted(set().union(*data)))
                db.execute(f"INSERT INTO attendance.{table} ({names}) SELECT {names} FROM jsonb_populate_recordset(null::attendance.{table}, %s)",
                           (json.dumps(data),))
            self.now[table] = h
        sequences = dict(self.rows(state["$seq"])) if state.get("$seq") else {}
        for table in _tables():
            if "id" in _columns(table):
                last = sequences.get(f"{table}_id_seq")
                db.execute("SELECT setval(pg_get_serial_sequence(%s, 'id'), %s, %s)", (f"attendance.{table}", last or 1, last is not None))
        from app.staff_attendance import pg
        pg._wrote()

    def differences(self, state: dict) -> list[str]:
        out = []
        for table in _tables():
            h = state.get(table)
            found = [r[0] for r in _db().execute(f"SELECT to_jsonb(x) FROM attendance.{table} x").fetchall()]
            wanted = [_row(table, r) for r in self.rows(h)] if h else []
            # the old daily trial check (Anril has its own trials); templates_day: the old app ran with DRY_RUN, which returns
            # before claiming the day, and the recorded companies had no WhatsApp account, so the day claim is all there is
            if table == "server_kv":
                wanted, found = ([r for r in rows if r.get("key") not in ("trial_day", "templates_day")] for rows in (wanted, found))
            drop = IGNORED_COLUMNS | ({"at"} if table == "seen_messages" else set())
            a = sorted(json.dumps({k: _number(v) for k, v in r.items() if k not in drop and v is not None}, sort_keys=True, ensure_ascii=False) for r in wanted)
            b = sorted(json.dumps({k: _number(v) for k, v in r.items() if k not in drop and v is not None}, sort_keys=True, ensure_ascii=False) for r in found)
            if a == b:
                self.now[table] = h
                continue
            self.now[table] = "?"
            missing, extra = list((collections.Counter(a) - collections.Counter(b)).elements()), list((collections.Counter(b) - collections.Counter(a)).elements())
            out.append(f"table {table}:\n      old app: {missing[:3]}\n      here:    {extra[:3]}")
        return out


def _tables() -> list[str]:
    _columns("companies")
    return sorted(_cols)


def _number(v):
    return int(v) if isinstance(v, float) and v.is_integer() else v


# ---------- calls that took the web request ----------

def _link_of(rec: Recording, step: dict, kinds: tuple) -> str:
    """The token of the page that was sent: its address was not written down. The link this call used up; for a refusal the
    newest link of that kind: one used or too old when the answer was "expired or already used", else one still open."""
    from app.staff_attendance import i18n
    before, after = ({r["token"]: r for r in rec.rows(step[k]["links"])} for k in "bz")
    used = [t for t, r in after.items() if r["used_at"] and not before[t]["used_at"]]
    dead = step["r"]["message"] in [i18n.t(lang, "ck.expired") for lang in i18n.LANGS]
    others = sorted((r for r in before.values() if r["kind"] in kinds),
                    key=lambda r: ((bool(r["used_at"]) or r["expires_at"] < step["now"]) == dead, r["expires_at"]))
    return used[0] if used else others[-1]["token"] if others else ""


ADAPT = {  # (request, body) -> what our function takes
    "checkin.submit": lambda rec, step, req, body: [_link_of(rec, step, ("in", "out", "check")), body, req.ip],
    "checkin.leaveSubmit": lambda rec, step, req, body: [_link_of(rec, step, ("leave",)), body],
}


class _Bucket:
    """Our storage for selfies; the photos themselves are not compared (the old app kept them as files)."""

    def upload(self, *_):
        pass

    def download(self, _path):
        return b"jpeg"

    def remove(self, _paths):
        pass


def _google(step: dict, random_left: list):
    """Google as simulate.js faked it at that point of the run: the recording kept only whether Google was set up, not the
    calls. → a stand-in for drive._http"""
    import httpx
    i, made = step["i"], []

    def reply(status, body=None, content=None):
        return httpx.Response(status, content=content) if content is not None else httpx.Response(status, json=body or {})

    def fake_496(method, url, **kw):  # simulate.js:496, the Drive connect: ids numbered by all Google calls of the run
        made.append(url)
        n = len(made) + 1  # + the connect's own code exchange, made before these steps
        if url.startswith("https://oauth2.googleapis.com/token"):
            return reply(200, {"access_token": "at", "refresh_token": "rt"})
        if "/upload/drive/v3/files" in url:
            return reply(200, {"id": f"drivefile{n}"})
        if "/drive/v3/files?fields=id" in url:
            return reply(200, {"id": f"folder{n}"})
        return reply(204) if method == "DELETE" else reply(200, content=b"jpeg-from-drive")

    def fake_940(method, url, **kw):  # simulate.js:940, folders deleted by hand in Drive: Google answers 404 for them
        if url.startswith("https://oauth2.googleapis.com/token"):
            return reply(200, {"access_token": "at"})
        if "/drive/v3/files?fields=id" in url:
            if (kw["json"].get("parents") or [None])[0] == "gone-person":
                return reply(404, {"error": {"message": "File not found"}})
            made.append(kw["json"]["name"])
            return reply(200, {"id": f"new-{len(made)}"})
        if "/upload/drive/v3/files" in url:
            meta = json.loads(kw["content"].split(b"\r\n")[3])
            if meta["parents"][0] == "gone-month":
                return reply(404, {"error": {"message": "File not found"}})
            return reply(200, {"id": "up-" + repr(random_left.pop(0))})  # String(Math.random()), as recorded
        return reply(200)

    def no_network(*_, **__):
        raise ConnectionError("no network in the tests")

    return fake_496 if 1089 <= i <= 1295 else fake_940 if 3051 <= i <= 3147 else no_network


# ---------- comparing ----------

SITE = "https://attendance.example.com"  # the old app's address while recording
PAGES = {"c": "c", "s": "c", "l": "l", "me": "s"}  # our page -> the old one (a surprise check used the check-in page)


def _old_links(text: str) -> str:
    """Our links (links.py) written as the old app wrote them."""
    text = re.sub(rf"{SITE}/attendance/screen/([0-9]+)-", rf"{SITE}/qr/\1/", text)
    text = text.replace(f"{SITE}/dashboard/staff-attendance/reports?", f"{SITE}/admin/excel?type=monthly&")
    text = text.replace(f"{SITE}/dashboard/staff-attendance", f"{SITE}/admin")
    return re.sub(rf"{SITE}/attendance/(c|s|l|me)/", lambda m: f"{SITE}/{PAGES[m[1]]}/", text)


def _clean(v):
    """Without empty fields (undefined / null), whole numbers as int, media ids alike."""
    if isinstance(v, dict):
        return {str(k): _clean(x) for k, x in v.items() if x is not None and not callable(x)}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    if isinstance(v, (set, frozenset)):
        return sorted((_clean(x) for x in v), key=str)
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, float):
        return int(v) if v.is_integer() else round(v, 9)
    if type(v).__name__ == "Ctx":
        return _clean({"user": v.user, "company": v.company, "view": v.view, "branch_id": v.branch_id, "by": v.by})
    if isinstance(v, bytes) and v[:2] == b"PK":
        return _clean(_cells(v))
    if isinstance(v, str):
        return re.sub(r"\bmedia-\d+\b", "media-#", _old_links(v))
    return v


def _diff(old, new, where="answer") -> list[str]:
    if isinstance(old, dict) and isinstance(new, dict):
        out = []
        for k in sorted(set(old) | set(new)):
            if old.get(k) != new.get(k):
                out += _diff(old.get(k), new.get(k), f"{where}.{k}")
        return out
    if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        return [d for i, (a, b) in enumerate(zip(old, new)) if a != b for d in _diff(a, b, f"{where}[{i}]")]
    if isinstance(old, float) and isinstance(new, (int, float)) and math.isclose(old, new, rel_tol=1e-9):
        return []
    return [f"{where}:\n      old app: {str(old)[:900]}\n      here:    {str(new)[:900]}"]


def find(name: str):
    """The function here for an old name, or None."""
    module, _, fn = FUNCTION.get(name, name).partition(".")
    fn = fn if name in FUNCTION else snake(fn)
    try:
        return getattr(importlib.import_module(f"app.staff_attendance.{MODULE.get(module, module)}"), fn, None)
    except ModuleNotFoundError as e:
        if "staff_attendance" not in str(e):
            raise
        return None


def wanted_difference(name: str) -> str | None:
    return WANTED.get(name) or WANTED.get(name.split(".")[0] + ".")


def play(rec: Recording, line: str) -> list[str]:
    """What differs. The old tests gave the people they added themselves language and consent (simulate.js:30), so a step that
    differs is also tried that way."""
    from app.staff_attendance import db
    found = _play(rec, line)
    if not found or not re.match(r'\{"i":\d+,"f":"(admin\.addStaff|staffimport\.save|bot\.handle|employer\.handle)"', line):
        return found
    add = db.add_staff
    db.add_staff = lambda cid, s: add(cid, {"lang": "en", "consent_at": 1, **s})
    try:
        return min(found, _play(rec, line), key=len)
    finally:
        db.add_staff = add


def _play(rec: Recording, line: str) -> list[str]:
    """Run one recorded call here. → what differs"""
    from app.staff_attendance import clock, links, selfies, tokens, wa
    step = json.loads(line)
    fn = find(step["f"])
    args = [value(a) for a in step["a"]]
    if step["f"] in ADAPT:
        args = ADAPT[step["f"]](rec, step, *args)
    kwargs = {}
    plain = [p for p in inspect.signature(fn).parameters.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    needed = sum(p.default is p.empty for p in plain)
    while len(args) > needed and step["a"][len(args) - 1] == {"$undef": 1}:
        args.pop()
    if args and isinstance(args[-1], dict) and len(args) > len(plain):  # the old options object = our keyword arguments
        kwargs = args.pop()
    if callbacks := {"is_word", "is_staff_word"} & set(inspect.signature(fn).parameters):  # a function could not be written down
        from app.staff_attendance import bot
        kwargs |= dict.fromkeys(callbacks, bot.is_word)
    sent, uploads = [], []
    cfg, files = step.get("cfg") or {}, {k: base64.b64decode(b) for k, b in step.get("media") or []}
    random_left, tokens_left = list(step.get("rand") or []), list(step.get("tok") or [])

    def deliver(_company, payload):
        if payload["type"] == "template" and payload["template"]["name"] in cfg.get("fail", []):
            return False
        sent.append(json.loads(json.dumps(payload)))
        return True

    def upload(company, data, mime, filename):
        if company.get("status") == "suspended":
            return None
        uploads.append({"company": company["id"], "filename": filename, "mime": mime})
        return f"media-{len(uploads)}"

    def media(_company, media_id, max_bytes=5_000_000):
        data = files[media_id]
        if len(data) > max_bytes:
            raise ValueError("file too big")
        return data

    swaps = [(clock, "now", lambda: step["now"]), (wa, "_deliver", deliver), (wa, "upload", upload), (wa, "media", media), (links, "BASE", SITE),
             (selfies, "_store", _Bucket),
             (tokens, "new_bytes", lambda n: bytes.fromhex(tokens_left.pop(0)) if tokens_left else os.urandom(n))]
    from app.staff_attendance import surprise, templates
    swaps.append((surprise, "_random", lambda: random_left.pop(0) if random_left else 0.5))
    swaps.append((templates, "_url", lambda company: None))  # the recorded companies had no WhatsApp account (waba_id null)
    from app.staff_attendance import drive
    unseal = tokens.unseal  # the Drive key in the recorded database was sealed by the old app: it reads as itself
    swaps += [(drive, "_http", _google(step, random_left)), (drive, "_access", {}),
              (tokens, "unseal", lambda text, purpose: unseal(text, purpose) or ({"key": text} if purpose.startswith("drive-") and text else None))]
    before = [(m, n, getattr(m, n, None)) for m, n, _ in swaps]
    if step.get("b"):
        rec.load(step["b"])
    out = []
    try:
        for m, n, f in swaps:
            setattr(m, n, f)
        try:
            answer = fn(*args, **kwargs)
        except Exception as e:
            if step.get("err"):
                return []
            return [f"raised {type(e).__name__}: {e}\n" + "".join(traceback.format_tb(e.__traceback__)[-4:])]
    finally:
        for m, n, f in before:
            setattr(m, n, f)
    if step.get("err"):
        out.append(f"the old app raised {step['err']!r}, this answered {str(answer)[:200]}")
    elif step["f"] not in NO_ANSWER and not (isinstance(step.get("r"), dict) and "$skip" in step["r"]):
        old, new = _clean(value(step.get("r"))), _clean(answer)
        if old != new and not (old is None and new in (None, 0)):
            out += _diff(old, new)
    if step.get("b"):
        old, new = _clean(step["out"]), _clean(sent)
        if old != new and sorted(map(str, old)) != sorted(map(str, new)):
            out += _diff(old, new, "sent")
        old = [{k: v for k, v in u.items() if k != "bytes"} for u in step.get("up") or []]
        if old != uploads:
            out += _diff(old, uploads, "uploads")
        out += rec.differences(step["z"])
    return out


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    verbose, names = "-v" in argv, [a for a in argv if not a.startswith("-")]
    rec, bad = Recording(), 0
    for name in sorted(rec.steps):
        if names and not any(name == n or name.startswith(n + ".") for n in names):
            continue
        why, fn = wanted_difference(name), find(name)
        if why or fn is None:
            print(f"{'left out' if why else 'MISSING '}  {name:32} {len(rec.steps[name]):5} calls  {why or ''}")
            bad += not why
            continue
        if "--list" in argv:
            print(f"here      {name:32} {len(rec.steps[name]):5} calls")
            continue
        wrong = []
        for line in rec.steps[name]:
            step = int(re.match(r'\{"i":(\d+)', line).group(1))
            if f"{name}#{step}" in WANTED:
                continue
            found = play(rec, line)
            if found:
                wrong.append((step, found))
        bad += bool(wrong)
        print(f"{'DIFFERS ' if wrong else 'same    '}  {name:32} {len(rec.steps[name]) - len(wrong)}/{len(rec.steps[name])}", flush=True)
        for step, found in wrong[: 6 if verbose else 1]:
            print(f"   #{step} " + "\n   ".join(found[:4]))
    return 1 if bad else 0


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)  # only here: in pytest it would silence every test after this one
    sys.exit(main(sys.argv[1:]))
