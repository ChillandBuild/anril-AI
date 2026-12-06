"""export_corpus must refuse to write client text anywhere inside the repo."""
from pathlib import Path

from evals.instruction_check import export_corpus


def test_refuses_dirs_inside_repo(tmp_path):
    root = export_corpus.REPO_ROOT
    assert export_corpus.is_inside_repo(root)
    assert export_corpus.is_inside_repo(root / "backend" / "evals" / "instruction_check" / "fixtures")
    assert export_corpus.is_inside_repo(root / "new_dir_not_created_yet")


def test_allows_dirs_outside_repo(tmp_path):
    assert not export_corpus.is_inside_repo(tmp_path)


def test_main_refuses_before_touching_db_or_disk(capsys):
    target = export_corpus.REPO_ROOT / "backend" / "should_never_exist_corpus"
    assert export_corpus.main(["x", str(target)]) == 2
    assert "refusing" in capsys.readouterr().out
    assert not Path(target).exists()


def test_main_needs_an_argument(capsys):
    assert export_corpus.main(["x"]) == 2
