"""Money rules for the paid exam: its own ledger file, one cap, one second try for a save without a bill."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from mem0.memory.utils import extract_json, remove_code_blocks

from ..staging_meter import Meter, NoBill
from .setups import ANTHROPIC, SETUPS, ask_claude


class UnusableAnswer(RuntimeError):
    """The charge is known, but the answer cannot be used. The run goes on and the turn counts as failed."""


class ExamMeter(Meter):
    def __init__(self, path, key, *, cap, limits, unknown_allowed=0, setup="luna", claude_key=None):
        """unknown_allowed: how many calls with an unclear charge the approval covers. Each one stays in the
        ledger as held, at its full reserved amount. One more stops the exam. Only a save whose answer came back
        without a bill is sent again, once. A timeout, a reply or a search is never sent again."""
        super().__init__(path, key, cap=cap, limits=limits)
        self.setup, self.routes, self._claude_key = setup, SETUPS[setup], claude_key
        if not claude_key and any(r.provider == ANTHROPIC for r in self.routes.values()):
            raise ValueError("Missing Anthropic key")
        self._unknown_allowed = unknown_allowed
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS no_bill(call_id INTEGER PRIMARY KEY, why TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS made_by(call_id INTEGER PRIMARY KEY, setup TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS receipts(provider_id TEXT PRIMARY KEY, cost INTEGER NOT NULL,
                prompt INTEGER NOT NULL, checked INTEGER NOT NULL DEFAULT 0)""")

    def _rows(self, where):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(f"SELECT id FROM calls WHERE {where}").fetchall()

    def halted(self):
        return bool(self._rows("status NOT IN ('settled','held')")) or self._refused

    _refused = False

    def _reserve(self, role, model, amount):
        try:
            call = super()._reserve(role, model, amount)
        except RuntimeError:
            self._refused = True
            raise
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO made_by VALUES(?,?)", (call, self.setup))
        return call

    def _send(self, role, body):
        route = self.routes.get(role)
        try:
            if route and route.provider == ANTHROPIC:
                return ask_claude(self._claude_key, route, role, body)
            return super()._send(role, body)
        except RuntimeError as exc:
            if str(exc)[-3:] in ("400", "401", "402", "403", "404", "413"):
                self._refused = True   # the request, key or account is wrong: every next call would fail too
            raise

    @staticmethod
    def _is_object(text):
        """What Mem0 itself accepts as the answer to a save."""
        text = remove_code_blocks(text)
        try:
            return isinstance(json.loads(text, strict=False), dict)
        except json.JSONDecodeError:
            return isinstance(json.loads(extract_json(text), strict=False), dict)

    def chat(self, messages, role, *, temperature=None):
        if self.routes[role].provider == ANTHROPIC:
            temperature = None   # these Claude models refuse it
        return super().chat(messages, role, temperature=temperature)

    def _verify_embedding(self, generation, cost, prompt):
        """The charge came with the answer and is counted. Its receipt takes about 10 s, so confirm() asks later."""
        if not generation:
            raise RuntimeError("No embedding receipt ID")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO receipts(provider_id,cost,prompt) VALUES(?,?,?)", (generation, cost, prompt))

    def waiting(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT COUNT(*) FROM receipts WHERE checked=0").fetchone()[0]

    def confirm(self):
        """Checks every receipt still open. One that is missing or different stops the exam."""
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT provider_id,cost,prompt FROM receipts WHERE checked=0").fetchall()

        def check(row):
            try:
                super(ExamMeter, self)._verify_embedding(*row)
            except Exception as exc:
                return exc
        with ThreadPoolExecutor(4) as pool:
            problems = list(pool.map(check, rows))
        with closing(sqlite3.connect(self.path)) as db, db:
            for (generation, *_), problem in zip(rows, problems):
                if problem:
                    db.execute("UPDATE calls SET status='failed' WHERE provider_id=?", (generation,))
                else:
                    db.execute("UPDATE receipts SET checked=1 WHERE provider_id=?", (generation,))
        if any(problems):
            raise RuntimeError("An embedding receipt is missing or different") from next(filter(None, problems))

    def _call(self, role, body, bound, parse):
        try:
            return self._once(role, body, bound, parse)
        except NoBill as lost:
            if role != "writer" or self.halted():
                raise
            why = lost.why
        text, usage = self._once(role, body, bound, parse)
        return text, {**usage, "resent_after": why}

    def _once(self, role, body, bound, parse):
        unusable = []

        def check(data):
            if role == "embed" or data.get("provider") != self.routes[role].provider:
                return parse(data)   # a wrong route or vector stops the exam
            try:
                return parse(data)
            except (ValueError, KeyError, TypeError) as exc:
                unusable.append(exc)

        try:
            result = super()._call(role, body, bound, check)
        except Exception as exc:
            unclear = self._rows("status='failed' AND cost_nusd IS NULL")
            if isinstance(exc, NoBill) and len(unclear) == 1:
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute("INSERT INTO no_bill VALUES(?,?)", (unclear[0][0], json.dumps(exc.why)))
            if len(unclear) == 1 and len(self._rows("status='held'")) < self._unknown_allowed:
                self.hold_unknown(unclear[0][0], bound)
            raise
        if unusable:
            raise UnusableAnswer(role) from unusable[0]
        return result


class Replay:
    """The same case again with other replies: memories and searches come from the first run, only replies are asked."""

    def __init__(self, api, first, vectors):
        self.api, self._left, self._vectors, self._drifted = api, iter(first["calls"]), iter(vectors), False

    def halted(self):
        return self._drifted or getattr(self.api, "halted", lambda: False)()

    def _next(self, role, request):
        call = next(self._left, None)
        if not call or (call["role"], call["request"]) != (role, request):
            self._drifted = True
            raise RuntimeError("The replay is no longer the same conversation")
        return call

    def chat(self, messages, role, **options):
        call = self._next(role, messages)
        if role == "reply":
            return self.api.chat(messages, role, **options)
        if "error" in call:
            raise RuntimeError(call["error"])
        return call["output"], {"replayed": True}

    def embed(self, text, task):
        call, vector = self._next("embed", {"text": text, "task": task}), next(self._vectors)
        if "error" in call:
            raise RuntimeError(call["error"])
        return vector
