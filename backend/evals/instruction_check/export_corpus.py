"""Export knowledge_documents texts to a folder OUTSIDE the repo, for run.py. Read-only select.

    cd backend && .venv/bin/python -m evals.instruction_check.export_corpus /tmp/instr_corpus
    .venv/bin/python -m evals.instruction_check.run /tmp/instr_corpus

Writes one <id8>_source_text.txt / <id8>_full_text.txt per non-empty text (source_text = the raw
upload, full_text = the AI-sorted facts-only text) plus index.json (file, name, kind, chars).
It is client data: the folder must not be inside the repo, so it can never be committed.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

REPO_ROOT = HERE.parents[2]


def is_inside_repo(path: Path) -> bool:
    """True when `path` is the repo root or anywhere below it (symlinks resolved)."""
    resolved = Path(path).expanduser().resolve()
    return resolved == REPO_ROOT or REPO_ROOT in resolved.parents


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: python -m evals.instruction_check.export_corpus <dir outside the repo>")
        return 2
    out = Path(argv[1]).expanduser()
    if is_inside_repo(out):
        print(f"refusing: {out} is inside the repo ({REPO_ROOT}); client text must never land in git. Pick a folder outside it, e.g. /tmp/instr_corpus")
        return 2
    out.mkdir(parents=True, exist_ok=True)

    from app.db.supabase import get_supabase  # lazy: the path check needs no database

    rows = get_supabase().table("knowledge_documents").select("id,name,full_text,source_text").execute().data or []
    meta = []
    for r in rows:
        for kind in ("source_text", "full_text"):
            text = (r.get(kind) or "").strip()
            if not text:
                continue
            fn = f"{str(r['id'])[:8]}_{kind}.txt"
            (out / fn).write_text(text, encoding="utf-8")
            meta.append({"file": fn, "name": r["name"], "kind": kind, "chars": len(text)})
    (out / "index.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(len(meta), "files ->", out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
