"""How often a follow-up chip repeats, per day, for one character (AstroTamil asked for it on 8 Dec 2026: today's number
and again a week after the 8 Dec changes went live). Read-only.

Two numbers per day, over the chips shown to each person (companion_chips, source "shown"):
  topic asked   the chip's topic (chip_repeats.topics, word lists) was already asked by that person in the 7 days before
  shown before  the same chip text was shown to that person earlier (in this window)
Chips with no listed topic are counted apart: the word lists can't judge them (live code falls back to meaning-match).

    cd backend && python -m scripts.chip_repeat_rate --companion <companion uuid> --days 10
8 Dec run, Jothidar AI (3-8 Dec): topic asked 34 of 216 (16%), 0 since 5 Dec; shown before 123 of 216 (57%).
"""
import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from app.companion import chip_repeats
from app.companion.chip_pair import _norm   # the live code's same-chip rule
from app.db.supabase import get_supabase

IST = timedelta(hours=5, minutes=30)
ASKED_DAYS = 7


def _rows(table: str, column: str, companion_id: str, since: str, **eq) -> list[dict]:
    q = get_supabase().table(table).select(f"end_user_id, created_at, {column}")
    q = q.eq("companion_id", companion_id).gte("created_at", since)
    for k, v in eq.items():
        q = q.eq(k, v)
    out, start = [], 0
    while True:
        page = q.order("created_at").range(start, start + 999).execute().data
        out += page
        if len(page) < 1000:
            return out
        start += 1000


def report(companion_id: str, days: int) -> list[str]:
    now = datetime.now(timezone.utc)
    chips = _rows("companion_chips", "text", companion_id, (now - timedelta(days=days)).isoformat(), source="shown")
    asked = _rows("companion_messages", "content", companion_id, (now - timedelta(days=days + ASKED_DAYS)).isoformat(),
                  role="user")
    when = lambda r: datetime.fromisoformat(r["created_at"])   # noqa: E731
    questions = defaultdict(list)
    for q in asked:
        questions[q["end_user_id"]].append((when(q), chip_repeats.topics(q["content"] or "")))
    per_day = defaultdict(lambda: [0, 0, 0, 0])   # shown, topic asked, no listed topic, shown before
    seen = defaultdict(set)
    for c in chips:
        at, person, text = when(c), c["end_user_id"], _norm(c["text"])
        row = per_day[(at + IST).date().isoformat()]
        row[0] += 1
        topics = chip_repeats.topics(text)
        before = set().union(*[t for t_at, t in questions[person]
                               if at - timedelta(days=ASKED_DAYS) <= t_at <= at + timedelta(seconds=5)])
        if not topics:
            row[2] += 1
        elif topics & before:
            row[1] += 1
        row[3] += text in seen[person]
        seen[person].add(text)
    if not per_day:
        return ["no chips shown in this window"]

    def line(label: str, r: list[int]) -> str:
        return (f"{label:10s}: shown {r[0]:4d}  topic asked {r[1]:4d} ({r[1] / r[0]:4.0%})  "
                f"no listed topic {r[2]:4d}  shown before {r[3]:4d} ({r[3] / r[0]:4.0%})")
    total = [sum(col) for col in zip(*per_day.values())]
    return [line(day, per_day[day]) for day in sorted(per_day)] + ["", line("all", total)]


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--companion", required=True, help="the character's id (companions.id)")
    ap.add_argument("--days", type=int, default=10)
    args = ap.parse_args()
    print("\n".join(report(args.companion, args.days)))
