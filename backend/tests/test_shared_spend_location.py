"""The spending guard, spending ledger and model registry are engine-neutral.

They moved out of Ninai's `memory_v3/standard` into `memory_v3/shared` (consolidation, 2026-12-23) so
Mem0 production runs with no Ninai code at all. These tests pin that:
- the three modules live in `memory_v3.shared` and Mem0's engine uses those exact classes;
- nothing named `memory_v3.standard` is importable in this branch;
- there is still exactly ONE SpendLedger implementation (moved, never copied), so one budget cannot be
  counted by two ledgers.
"""
import importlib


import pytest


def test_shared_modules_import():
    for name in ("registry", "spend_guard", "spend_ledger"):
        importlib.import_module(f"app.companion.memory_v3.shared.{name}")


def test_ninai_standard_package_is_absent():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("app.companion.memory_v3.standard")


def test_mem0_engine_uses_the_shared_classes():
    from app.companion.memory_v3 import mem0_native
    from app.companion.memory_v3.shared import registry, spend_guard, spend_ledger

    assert mem0_native.SpendLedger is spend_ledger.SpendLedger
    assert mem0_native.SpendGuard is spend_guard.SpendGuard
    assert mem0_native.Registry is registry.Registry
    assert spend_guard.SpendLedger is spend_ledger.SpendLedger  # the guard wraps the same ledger class


def test_one_spend_ledger_implementation():
    import pathlib

    backend = pathlib.Path(__file__).resolve().parents[1]
    hits = [
        p for p in (backend / "app").rglob("*.py")
        if "class SpendLedger" in p.read_text(encoding="utf-8")
    ]
    assert [p.relative_to(backend).as_posix() for p in hits] == ["app/companion/memory_v3/shared/spend_ledger.py"]
    # Fail-closed, reservation, settlement, unknown billing and restart behaviour are pinned by the
    # existing ledger suites, repointed to the shared path: test_unified_spend_ledger,
    # test_unified_spend_new_guards, test_shared_spend_integration, test_provider_http.
