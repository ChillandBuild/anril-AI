"""Exercise the full runner with tiny synthetic fixtures and no credentials."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from evals.companion_memory import phase2_causal_eval as ev
from tests.fixtures.phase2_synthetic.regression12 import write_regression12


@pytest.fixture
def run(tmp_path, tmp_path_factory, monkeypatch):
    # Outside tmp_path: that is the run's output folder and must start empty.
    monkeypatch.setattr(ev, "REGRESSION_12_DIR", write_regression12(tmp_path_factory.mktemp("data")))
    ds, cases = ev.load_dataset("regression12")
    case = cases[0]
    case["turns"] = case["turns"][:2]
    case["probes"] = [["trial", 2, "What happened?"]]
    monkeypatch.setattr(ev, "load_dataset", lambda name: (ds, [case]))

    def invoke(**options):
        defaults = dict(dataset_name="regression12", approaches=["A"], cap_inr=25,
                        output_root=tmp_path, offline_mock=True)
        return ev.execute_evaluation(**{**defaults, **options})

    invoke.case = case
    return invoke


def test_modes_settings_and_cutoffs_are_bound(run, tmp_path, monkeypatch):
    run()
    before = (tmp_path / "run_report.json").read_bytes()
    for change in (dict(cap_inr=26), dict(approaches=["B"]), dict(dataset_name="holdout30-v2"),
                   dict(offline_mock=False), dict(offline_mock=False, approve_paid=True)):
        with pytest.raises(ValueError):
            run(**change)
    assert before == (tmp_path / "run_report.json").read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(ev, "MODEL_ID", "different")
        with pytest.raises(ValueError):
            run()
    run.case["probes"][0][1] = 1
    with pytest.raises(ValueError):
        run()


@pytest.mark.parametrize("pattern", [
    "approach-*/snapshot-*.json", "approach-*/ledger.json", "embed_cache.json",
    "approach-*/blind_packets_layer1.json", "experiment-budget.json", "run_report.json",
    "experiment-manifest.json",
])
def test_corrupt_or_missing_artifacts_block_resume(run, tmp_path, pattern):
    run()
    file = next(tmp_path.glob(pattern))
    raw = file.read_bytes()
    obj = json.loads(raw)
    if pattern.startswith("approach-*/snapshot"):
        obj["trial"]["final_handoff_text"] = "corrupt"
    else:
        obj = {}
    file.write_text(json.dumps(obj))
    with pytest.raises(ValueError):
        run()
    file.unlink()
    with pytest.raises(ValueError):
        run()
    file.write_bytes(raw)
    run()


def test_legacy_directory_and_live_without_approval(run, tmp_path):
    with pytest.raises(ValueError):
        run(offline_mock=False)
    (tmp_path / "unverified.json").write_text("{}")
    with pytest.raises(ValueError):
        run()


def test_simultaneous_process_cannot_enter(tmp_path):
    from evals.companion_memory.phase2_artifacts import run_lock
    with run_lock(tmp_path):
        child = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys; from pathlib import Path; "
             "from evals.companion_memory.phase2_artifacts import run_lock; "
             "run_lock(Path(sys.argv[1])).__enter__()", str(tmp_path)],
            capture_output=True, text=True, timeout=10, check=False,
        )
    assert child.returncode and "already locked" in child.stderr


def test_interrupted_run_must_resolve_before_resume(run, tmp_path):
    calls = []
    def timeout(*args):
        calls.append(1)
        raise TimeoutError("unconfirmed request")

    with pytest.raises(Exception, match="(?i)extract|unconfirmed|timeout"):
        run(chat_transport_factory=lambda _: timeout)
    assert len(calls) == 1
    with pytest.raises(ev.UnknownBillingError):
        run()
    row_path = next(tmp_path.glob("approach-*/ledger.json"))
    rows = json.loads(row_path.read_bytes())
    idx = next(i for i, row in enumerate(rows) if row["state"] == "unknown_billing")
    ev.reconcile_run_charge(tmp_path, "A", idx, evidence="simulated provider zero", confirmed_units=0)
    assert run()["approaches"]["A"]["packets_count"] == 1
    with pytest.raises(ValueError):
        ev.reconcile_run_charge(tmp_path, "A", idx, evidence="duplicate", confirmed_units=0)


def test_live_refuses_unapproved_and_over_cap_before_dispatch(run):
    with pytest.raises(ValueError, match="ceiling"):
        run(dataset_name="holdout30-v2", cap_inr=25.001, offline_mock=False, approve_paid=True)
    for x in [0, -1, float("inf"), float("nan")]:
        with pytest.raises(ValueError):
            run(cap_inr=x)
