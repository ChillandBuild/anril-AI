"""Publish reviewed synthetic staging turns to the isolated Memory Lab server."""
import argparse
import json
import os
from pathlib import Path

from app.companion import memory_lab as lab
from .staging_feed import staging_feed, serve


def assemble(root, grades):
    events = []
    reviews = {}
    matched = set()
    for result_path in sorted(root.glob("*/*/result.json")):
        result = json.loads(result_path.read_text())
        page = json.loads(result_path.with_name("events.json").read_text())
        if page["tenantId"] != "a" or page["hasMore"]:
            raise ValueError("Unexpected event page")
        for row in page["events"]:
            row.pop("eventId")
            lab._check_row(row,"a")
            if row["engine"] != result_path.parent.name or row["chatSource"] != "playground":
                raise ValueError("Mixed scope")
            events.append(row)
            if row["stage"] != "final_reply" or row["traceId"] != result["trace"]:
                continue
            if row["outcome"] != "passed" or row["traceId"] not in grades:
                continue
            grade = grades[row["traceId"]]
            if grade not in ("correct","incorrect","inconclusive"):
                raise ValueError("Invalid grade")
            key = lab.review_key(row)
            if key in reviews or row["traceId"] in matched:
                raise ValueError("Duplicate grade")
            matched.add(row["traceId"])
            reviews[key] = grade
    if matched != set(grades):
        raise ValueError("Unmatched grades")
    return sorted(events,key=lambda e:e["at"]), reviews


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    events, reviews = assemble(args.root,json.loads((args.root/"grades.json").read_text()))
    path = args.root/"reviews.json"
    path.write_text(json.dumps(reviews,indent=2))
    os.environ["MEMORY_LAB_REVIEWS_FILE"] = str(path.resolve())
    with staging_feed(args.root):
        for event in events:
            lab.write_event(event)
        rows, cursor = [], 0
        while True:
            page = lab.read_page("a",cursor,100)
            rows.extend(page["events"])
            if not page["hasMore"]:
                break
            cursor = int(page["nextCursor"])
        if len(rows)!=len(events) or sum("verdict" in r for r in rows)!=len(reviews):
            raise RuntimeError("Review readback failed")
        print(len(rows),"events and",len(reviews),"reviewed answers",flush=True)
        serve()


if __name__ == "__main__":
    main()
