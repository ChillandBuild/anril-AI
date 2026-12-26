"""One source of truth for spending limits: the client's saved AI policy.

The ledger keeps its own copy because it must check limits inside its own transaction. This module keeps
the copy equal to the policy: on every policy save, at start-up for every client, and again right before
each paid call. Only the limits change; usage and held reservations live in other tables and are never
touched, so lowering or raising a limit keeps today's spend.

A policy with no daily and no monthly limit gets a limit of zero: no limit set means no paid calls, never
"unlimited".
"""

from __future__ import annotations

import logging
from typing import Any

from ..agent_config import AgentConfigStore, ClientPolicy
from .ledger import SpendingLedger

logger = logging.getLogger(__name__)
_FIELDS = ("daily_limit_pico", "monthly_limit_pico", "emergency_allowance_pico", "budget_timezone")


def budget_from_policy(policy: ClientPolicy) -> dict[str, Any]:
    daily, monthly = policy.daily_limit_usd_pico, policy.monthly_limit_usd_pico
    if daily is None and monthly is None:
        daily = 0
    return {
        "daily_limit_pico": daily,
        "monthly_limit_pico": monthly,
        "emergency_allowance_pico": int(policy.emergency_allowance_usd_pico or 0),
        "budget_timezone": policy.budget_timezone or "UTC",
    }


def ensure_budget(ledger: SpendingLedger, policy: ClientPolicy) -> bool:
    """Make the ledger's limits equal the policy's. Returns True when it had to change them."""
    wanted = budget_from_policy(policy)
    current = ledger.get_budget(policy.tenant_id)
    if current is not None and all(current.get(k) == wanted[k] for k in _FIELDS):
        return False
    ledger.configure_budget(policy.tenant_id, **wanted)
    logger.info("release_b: spending limits synced for one client (policy v%s)", policy.policy_version)
    return True


def sync_all(ledger: SpendingLedger, config_store: AgentConfigStore) -> int:
    """At start-up: the two files may have been written apart by a crash. Policy wins."""
    changed = 0
    for tenant_id in config_store.list_policy_tenants():
        policy = config_store.get_policy_internal(tenant_id)
        if policy is not None and ensure_budget(ledger, policy):
            changed += 1
    return changed


def attach(ledger: SpendingLedger, config_store: AgentConfigStore) -> None:
    """Every later policy save reaches the ledger before the save returns."""
    config_store.add_policy_listener(lambda policy: ensure_budget(ledger, policy))
