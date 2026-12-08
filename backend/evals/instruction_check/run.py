"""Measure the "reads like instructions" check over a folder of text files. No AI, no network, no DB.

    cd backend && .venv/bin/python -m evals.instruction_check.run [CORPUS_DIR]

CORPUS_DIR defaults to the synthetic fixtures next to this file. If it holds an index.json
(a list of {file, name, kind}) the table shows each document's name and kind
(source_text = raw upload, full_text = sorted facts-only text); otherwise every *.txt is
listed with kind "-". Prints: file, kind, lines_flagged, lines_total, ratio, flagged?.
Never writes anything and never copies the corpus anywhere.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent.parent))

from app.services import instruction_check  # noqa: E402


def _entries(corpus: Path) -> list[tuple[str, str, Path]]:
    index = corpus / "index.json"
    if index.exists():
        rows = json.loads(index.read_text(encoding="utf-8"))
        return [(r.get("name") or r["file"], r.get("kind", "-"), corpus / r["file"]) for r in rows]
    return [(p.name, "-", p) for p in sorted(corpus.glob("*.txt"))]


def main(argv: list[str]) -> None:
    corpus = Path(argv[1]) if len(argv) > 1 else HERE / "fixtures"
    print(f"corpus: {corpus}   MIN_LINES={instruction_check.MIN_LINES} MIN_RATIO={instruction_check.MIN_RATIO}")
    print(f"{'file':<62} {'kind':<12} {'flagged':>7} {'total':>6} {'ratio':>6}  flagged?")
    for name, kind, path in _entries(corpus):
        s = instruction_check.score(path.read_text(encoding="utf-8"))
        ratio = s.lines_flagged / s.lines_total if s.lines_total else 0.0
        label = name if len(name) <= 62 else name[:59] + "..."
        print(f"{label:<62} {kind:<12} {s.lines_flagged:>7} {s.lines_total:>6} {ratio:>6.2f}  {s.looks_like_instructions}")


if __name__ == "__main__":
    from app.services import token_meter
    token_meter.mark_process_as_testing()   # AI Spend: this run's spend is Testing, not the client's
    main(sys.argv)
