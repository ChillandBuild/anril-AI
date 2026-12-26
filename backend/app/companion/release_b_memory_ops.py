"""The dashboard's manual memory buttons (list, forget one, save now) for Release B agents.

Legacy agents return None from ``for_agent`` and keep their old path. A Release B agent is served only by
its Release B engine; when Release B is not running it gets ReleaseBUnavailableError, never legacy data.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone

from app.companion import release_b_bootstrap, release_b_runtime
from app.companion.release_b_engines.contract import Owner


@dataclass
class AgentMemory:
    svc: object
    engine_id: str
    tenant_id: str
    agent_id: str

    def owner(self, person_id: str) -> Owner:
        return Owner(self.tenant_id, self.agent_id, person_id)

    async def list(self, person_id: str) -> list[dict]:
        rows = await asyncio.to_thread(self.svc.engines[self.engine_id].list_records, self.owner(person_id))
        return [{"id": r.record_id, "text": r.text, "kind": r.kind, "learned_at": r.created_at} for r in rows]

    def correct(self, person_id: str, record_id: str, expected: str, text: str) -> str:
        owner = self.owner(person_id)
        service = self.svc.service
        with service._owner_lock(owner):
            now = datetime.now(timezone.utc)
            cfg = self.svc.config_store.resolve_effective(self.tenant_id, self.agent_id, budget_ok=True)
            if (cfg.engine != self.engine_id or self.engine_id != "mem0_oss" or service.memory_allowed(cfg, owner)
                    or service.pause.is_in_off_period(self.tenant_id, self.agent_id, now)
                    or service.jobs.pending_count(owner)
                    or service.jobs.is_being_saved(owner)
                    or (service.upkeep and record_id in service.upkeep.expired_ids(owner, now))):
                raise ValueError("Memory unavailable")
            def blocked():
                return service.forgetting.is_blocked(self.tenant_id, person_id, source="cache",
                                                     text=text, target_id=record_id, item_timestamp=now).blocked
            if blocked():
                raise ValueError("Memory unavailable")
            engine = service.engine_for(self.engine_id)
            saved = engine.correct_fact(owner, record_id, expected, text,
                                        calls=service.calls_for(owner, self.engine_id))
            if blocked():
                engine.forget_one(owner, record_id)
                raise ValueError("Memory unavailable")
            return saved

    async def forget(self, person_id: str, record_id: str) -> bool:
        return await asyncio.to_thread(self.svc.service.forget_one, self.engine_id, self.owner(person_id), record_id)

    async def save_now(self, person_id: str) -> str:
        """Saves this person's queued exchanges with this agent now; nobody else's work is touched."""
        import functools
        result = await asyncio.to_thread(functools.partial(self.svc.service.run_once, None,
                                                           only=self.owner(person_id)))
        return result.status


def for_agent(tenant_id: str, companion: dict) -> AgentMemory | None:
    """None for a legacy agent. Raises ReleaseBUnavailableError for a Release B agent Release B can't serve."""
    if not release_b_runtime.owns_agent(tenant_id, companion):
        return None
    svc = release_b_bootstrap.services()
    if svc is None:
        raise release_b_runtime.ReleaseBUnavailableError("Release B is not running", reason="runtime_unavailable")
    cfg = svc.config_store.get_agent_config_internal(tenant_id, str(companion["id"]))
    if cfg is None or cfg.engine not in svc.engines:
        raise release_b_runtime.ReleaseBUnavailableError("No Release B engine for this agent", reason="engine_missing")
    return AgentMemory(svc, cfg.engine, tenant_id, str(companion["id"]))
