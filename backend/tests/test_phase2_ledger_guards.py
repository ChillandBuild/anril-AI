"""Offline fault and restart simulations for the shared experimental INR cap."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from evals.companion_memory import phase2_causal_eval as ev


def make_budget(root, amount=25):
    return ev.ExperimentBudget(amount, root / "experiment-budget.json")


def open_ledger(root, budget, name="A"):
    return ev.ResumableLedger(
        root / f"approach-{name}" / "ledger.json", 25, experiment_budget=budget
    )


def reserve(ledger, key, units=100):
    return ledger.reserve(call_id=key, kind="write", model=ev.MODEL_ID,
                          req_hash=key, reserve_units=units)


def settle(ledger, idx, actual, state="ok"):
    ledger.reconcile(idx, state=state, units=actual, usage={}, elapsed_s=0.1)


def test_unresolved_stops_siblings_even_after_restart(tmp_path):
    b = make_budget(tmp_path)
    a, sibling = [open_ledger(tmp_path, b, n) for n in "AB"]
    first = reserve(a, "sent")
    ongoing = reserve(sibling, "ongoing")
    settle(a, first, 0, "unknown_billing")
    assert a.rows[0]["units"] == 100
    settle(sibling, ongoing, 30)
    with pytest.raises(ev.UnknownBillingError):
        reserve(sibling, "new")
    with pytest.raises(ev.UnknownBillingError):
        open_ledger(tmp_path, make_budget(tmp_path))
    with pytest.raises(ev.UnknownBillingError):
        ev.validate_experiment_ledgers(tmp_path, make_budget(tmp_path))
    assert json.loads(b.state_path.read_text())["reserved_or_spent_units"] == 130


def test_no_retry_without_confirmed_unbilled_or_explicit_authorization(tmp_path):
    b = make_budget(tmp_path)
    a = open_ledger(tmp_path, b)
    reserve(a, "after-dispatch")
    with pytest.raises(ev.UnknownBillingError):
        ev.validate_experiment_ledgers(tmp_path, make_budget(tmp_path))
    ev.resolve_uncertain_charge(tmp_path, b, a.path, 0, evidence="approved full charge",
                                charge_full_reservation=True)
    ev.validate_experiment_ledgers(tmp_path, b)
    again = open_ledger(tmp_path, b)
    assert again.spent_or_reserved_units() == 100
    with pytest.raises(ev.UnknownBillingError):
        reserve(again, "after-dispatch")
    ev.resolve_uncertain_charge(tmp_path, b, a.path, 0, evidence="approved retry",
                                authorize_retry=True)
    again = open_ledger(tmp_path, b)
    idx = reserve(again, "after-dispatch")
    settle(again, idx, 25)
    assert again.spent_or_reserved_units() == 125
    assert len(again.rows[0]["history"]) == 2
    assert again.rows[0]["history"][0]["prior_state"] == "reserved"
    with pytest.raises(ValueError):
        settle(again, idx, 1)
    with pytest.raises(ValueError):
        reserve(again, "after-dispatch")


def test_manual_confirmed_zero_and_multiple_unknown_charges(tmp_path):
    b = make_budget(tmp_path)
    a = open_ledger(tmp_path, b)
    for key in ("x", "y"):
        reserve(a, key)
    ev.resolve_uncertain_charge(tmp_path, b, a.path, 0, evidence="provider confirmed no bill",
                                confirmed_units=0)
    with pytest.raises(ev.UnknownBillingError):
        ev.validate_experiment_ledgers(tmp_path, b)
    ev.resolve_uncertain_charge(tmp_path, b, a.path, 1, evidence="usage receipt",
                                confirmed_units=45, authorize_retry=True)
    ev.validate_experiment_ledgers(tmp_path, b)
    again = open_ledger(tmp_path, b)
    assert again.spent_or_reserved_units() == 45
    reserve(again, "x")
    reserve(again, "y")


def test_clocked_overspend_is_not_clamped(tmp_path):
    b = make_budget(tmp_path)
    a, sibling = [open_ledger(tmp_path, b, n) for n in "AB"]
    idx = reserve(a, "x", 25 * ev.UNITS_PER_INR)
    with pytest.raises(ev.CapExceededError):
        settle(a, idx, 25 * ev.UNITS_PER_INR + 1)
    assert a.rows[0]["units"] == 25 * ev.UNITS_PER_INR + 1
    with pytest.raises(ev.CapExceededError):
        reserve(sibling, "y")
    with pytest.raises(ev.CapExceededError):
        ev.validate_experiment_ledgers(tmp_path, make_budget(tmp_path))
    with pytest.raises(ev.CapExceededError):
        make_budget(tmp_path, 30)


@pytest.mark.parametrize("cached", [True, False])
def test_parallel_25_inr_budget(tmp_path, cached):
    b = make_budget(tmp_path)
    ledgers = [open_ledger(tmp_path, b, n) for n in "ABC"]

    def task(i):
        ledger = ledgers[i % len(ledgers)]
        try:
            idx = reserve(ledger, f"req{i}", 3 * ev.UNITS_PER_INR)
        except ev.CapExceededError:
            return 0
        actual = (1 if cached else 3) * ev.UNITS_PER_INR
        settle(ledger, idx, actual)
        return actual

    with ThreadPoolExecutor(max_workers=8) as pool:
        actual_spend = sum(pool.map(task, range(36)))
    assert 0 < actual_spend <= 25 * ev.UNITS_PER_INR
    assert sum(led.spent_or_reserved_units() for led in ledgers) == actual_spend
    ev.validate_experiment_ledgers(tmp_path, make_budget(tmp_path))
    assert b.spent_inr() == actual_spend / ev.UNITS_PER_INR


def test_crash_after_ledger_before_aggregate_rebuilds_from_durable_charges(tmp_path):
    b = make_budget(tmp_path)
    a = open_ledger(tmp_path, b)
    idx = reserve(a, "q", 800)
    budget_before_settle = b.state_path.read_bytes()
    settle(a, idx, 200)
    b.state_path.write_bytes(budget_before_settle)
    reopened = make_budget(tmp_path)
    ev.validate_experiment_ledgers(tmp_path, reopened)
    assert json.loads(b.state_path.read_text())["reserved_or_spent_units"] == 200
    a.path.unlink()
    with pytest.raises(ev.UnknownBillingError):
        ev.validate_experiment_ledgers(tmp_path, make_budget(tmp_path))


def test_overrun_below_overall_cap_stops_experiment(tmp_path):
    b = make_budget(tmp_path)
    a, sibling = [open_ledger(tmp_path, b, n) for n in "AB"]
    with pytest.raises(ev.CapExceededError):
        settle(a, reserve(a, "x", 10), 11)
    assert a.rows[0]["units"] == 11
    with pytest.raises(ev.CapExceededError):
        reserve(sibling, "y")
    with pytest.raises(ev.CapExceededError):
        ev.validate_experiment_ledgers(tmp_path, make_budget(tmp_path))
