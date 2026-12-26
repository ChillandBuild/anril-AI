"""Runs Mem0 Native for chosen characters. Off unless the host turns it on.

A reply only writes its saved turn to a local list (mem0_deliveries); one worker feeds Mem0 from it. So a
slow or broken memory writer never costs the person their reply. When Mem0 cannot answer, the reply goes
out without memories and says so in the log and Memory Lab. It never switches to another memory engine.

MEM0_HISTORY_ROOT + MEM0_STORAGE_ENV  storage exists: forgetting works, even with memory switched off
ANRIL_MEM0_NATIVE_RUNTIME_ENABLED=1 and ANRIL_MEM0_NATIVE_AGENTS={"tenant": ["agent"]}  who uses it
ANRIL_MEM0_DAILY_CAP_INR=20  most one client can spend on memory in a day; past it, turns wait for tomorrow
"""
import asyncio
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from app.companion import memory_lab as lab

from .contracts import ProviderUnavailableError, ScopeError
from .mem0_deliveries import Deliveries
from .mem0_native import said_on as mem0_said_on
from .mem0_native_runtime import (Mem0NativeRuntime, RuntimeIdentity, RuntimeSession,
                                  is_mem0_native_runtime_enabled)
from .native_adapter import SharedPreferenceLayer

logger = logging.getLogger(__name__)
LOOKUP_SECONDS = 5
IDLE_SECONDS, RETRY_SECONDS, PRUNE_SECONDS = 1, 30, 3600
CLIENT_ID = "mem0_native"
_host = None


class _NoSideNotes(SharedPreferenceLayer):
    """The adapter would also keep the person's own sentences in this process and put them in later prompts.
    Mem0 is the only memory here, so forgetting has one place to clean."""

    def capture_from_text(self, *_args, **_kwargs):
        return []


@dataclass
class HostSession(RuntimeSession):
    """One conversation's handle: look up now, save later."""

    host: "Mem0Host" = None
    strict_lookup = False   # a failed lookup means a reply without memories, not a failed reply

    async def context_for(self, *args, **kwargs):
        try:
            runtime = await asyncio.wait_for(asyncio.to_thread(self.host.runtime), LOOKUP_SECONDS)
            session = RuntimeSession(runtime, self.identity, self.privacy_mode)
            return await asyncio.wait_for(session.context_for(*args, **kwargs), LOOKUP_SECONDS)
        except Exception:
            lab.emit(self.scope, "mem0_oss", "native_search", "failed", code="search_failed")
            raise

    async def record_saved_turn(self, user_row, assistant_row, *, said_at=None, said_on=None):
        mid, messages = self.saved_messages(user_row, assistant_row)
        i = self.identity
        outcome = await asyncio.to_thread(
            self.host.deliveries.add, i.idempotency_key(mid), i.tenant_id, i.agent_id, i.user_id,
            {"conversation": i.conversation_id, "message": mid, "messages": messages, "said_on": said_on,
             "lab": lab.origin_for(i.tenant_id)},
            said_at=time.time() if said_at is None else said_at)
        if outcome == "queued":
            self.host.wake.set()


class Mem0Host:
    def __init__(self, root, environment, agents, open_engine, has_room=lambda tenant: True, providers=None):
        self.environment, self.agents, self._open = environment, agents, open_engine
        self._has_room, self._paused, self.providers = has_room, set(), providers
        self.deliveries = Deliveries(Path(root) / f"deliveries-{environment}.sqlite3")
        self._runtime, self._opening = None, threading.Lock()
        self._writing = threading.Lock()   # held from claim to finish, so forgetting waits for a write in flight
        self.wake = asyncio.Event()

    def runtime(self):
        """Opened on first use, so a storage outage at start-up does not stop the whole app."""
        with self._opening:
            if self._runtime is None:
                self._runtime = Mem0NativeRuntime(self._open(), preference_layer=_NoSideNotes())
            return self._runtime

    def identity(self, tenant, agent, person, conversation=None):
        return RuntimeIdentity(environment=self.environment, tenant_id=tenant, client_id=CLIENT_ID,
                               user_id=person, profile_id=person, agent_id=agent, conversation_id=conversation)

    def owns(self, tenant, agent):
        return agent in self.agents.get(tenant, ())

    def _must_wait(self, tenant):
        try:
            return not self._has_room(tenant)
        except Exception as exc:   # one client's missing key must not hold up everyone else
            if tenant not in self._paused:
                logger.error("mem0: a client's account cannot be used (%s)", type(exc).__name__)
            return True

    def step(self) -> bool:
        """Save one turn. False when there is nothing to do."""
        with self._writing:
            runtime = self.runtime()   # before claiming: with storage down, turns simply keep waiting
            paused = {t for t in self.deliveries.waiting() if self._must_wait(t)}
            for _ in paused - self._paused:
                logger.error("mem0: a client's memories are waiting (daily limit reached or a charge is unclear)")
            self._paused = paused
            claimed = self.deliveries.claim(paused)
            if not claimed:
                return False
            seq, owner, item, _ = claimed
            identity = self.identity(*owner, item["conversation"])
            code = "failed"
            try:
                with lab.resumed(owner[0], item.get("lab")), mem0_said_on(item.get("said_on")):
                    result = runtime.ingest_messages(identity, item["messages"], message_id=item["message"])
                status = result["native_result"].get("native_status")
                code = None if status in ("ok", "no_memory", "deduplicated") else status or "unclear"
            except Exception as exc:
                code = type(exc).__name__
            if code:   # may already be paid for, so a person decides whether to send it again
                logger.error("mem0: saved turn %s parked (%s)", seq, code)
            self.deliveries.finish(seq, "parked" if code else "done", code)
            return True

    def forget(self, tenant, agent="", person="", *, everything=False):
        """A whole client goes only when asked for by name, never because an id came in empty."""
        if not (agent or person or everything):
            raise ScopeError("Say which character or person to forget")
        self.deliveries.erase(tenant, agent, person)
        with self._writing:
            engine = self.runtime().engine
            if person:
                engine.delete_scope(self.identity(tenant, agent or "any", person).to_scope(),
                                    user_level=not agent)
            else:
                engine.delete_partition(namespace=self.identity(tenant, "any", "any").recall_namespace,
                                        tenant_id=tenant, agent_id=agent or None)

    def facts(self, tenant, agent, person):
        return self.runtime().engine.get_all(self.identity(tenant, agent, person).to_scope())

    def forget_fact(self, tenant, agent, person, memory_id):
        """Waiting turns go too: one of them may say the same thing again."""
        self.deliveries.erase(tenant, agent, person)
        with self._writing:
            return self.runtime().engine.delete(self.identity(tenant, agent, person).to_scope(), memory_id)["deleted"]

    async def worker(self):
        pruned = 0.0
        while True:
            pause = IDLE_SECONDS
            try:
                if time.monotonic() - pruned > PRUNE_SECONDS or not pruned:
                    await asyncio.to_thread(self.deliveries.prune)
                    pruned = time.monotonic()
                if await asyncio.to_thread(self.step):
                    continue
            except Exception as exc:
                logger.error("mem0: worker waiting, storage not ready (%s)", type(exc).__name__)
                pause = RETRY_SECONDS
            self.wake.clear()
            try:
                await asyncio.wait_for(self.wake.wait(), pause)
            except asyncio.TimeoutError:
                pass

    def close(self):
        with self._writing, self._opening:
            if self._runtime:
                self._runtime.close()
            self.deliveries.close()


def _agents():
    if not is_mem0_native_runtime_enabled():
        return {}
    agents = json.loads(os.getenv("ANRIL_MEM0_NATIVE_AGENTS") or "{}")
    if not isinstance(agents, dict) or not all(
            tenant and isinstance(ids, list) and ids and all(isinstance(i, str) and i for i in ids)
            for tenant, ids in agents.items()):
        raise ValueError("ANRIL_MEM0_NATIVE_AGENTS must map each tenant to a list of agent ids")
    if overlap := set(agents) & set(json.loads(os.getenv("ANRIL_MEMORY_PILOT") or "{}")):
        raise ValueError(f"{len(overlap)} tenant(s) are set to use two memory engines")
    return agents


def start(scheduler_enabled):
    """Switched on without storage, or without a daily limit, stops the start-up: never half a memory."""
    global _host
    agents, root, environment = _agents(), os.getenv("MEM0_HISTORY_ROOT"), os.getenv("MEM0_STORAGE_ENV")
    if root:
        from app.companion.release_b_pg import require_local_allowed
        require_local_allowed("Legacy memory host")
    cap = float(os.getenv("ANRIL_MEM0_DAILY_CAP_INR") or 0)
    if agents and not (root and environment and cap > 0):
        raise ValueError("Mem0 Native is switched on without its storage or its daily spending limit")
    if not root:
        return None

    from .mem0_providers import TenantProviders

    providers = TenantProviders(root, environment, cap)

    def open_engine():
        from .mem0_storage import open_dedicated_engine

        if not agents:
            return open_dedicated_engine(environment=environment, embedder=None, erase_only=True)
        return open_dedicated_engine(environment=environment, embedder=providers.embedder(),
                                     writer=providers.writer())

    _host = Mem0Host(root, environment, agents, open_engine, providers.has_room, providers)
    return asyncio.create_task(_host.worker()) if agents and scheduler_enabled else None


async def stop(task):
    global _host
    host, _host = _host, None
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    if host:
        await asyncio.to_thread(host.close)


def owns_agent(tenant, agent):
    return _host is not None and _host.owns(tenant, agent)


def select(tenant, companion, conversation):
    if (not owns_agent(tenant, companion["id"]) or (companion.get("memory_level") or 1) < 2):
        return None
    if companion.get("_pilot"):
        raise ScopeError("Two memory engines are set for this character")
    return HostSession(runtime=None, identity=_host.identity(
        tenant, companion["id"], conversation["end_user_id"], conversation["id"]), host=_host)


async def owner_facts(tenant, agent, person):
    return await asyncio.to_thread(_host.facts, tenant, agent, person) if owns_agent(tenant, agent) else []


async def forget_fact(tenant, agent, person, memory_id):
    return await asyncio.to_thread(_host.forget_fact, tenant, agent, person, memory_id)


def forget(tenant, agent="", person="", *, everything=False):
    """Raises when Mem0 cannot be reached: never report something as forgotten when it may still be there."""
    if _host is None:
        if os.getenv("MEM0_HISTORY_ROOT"):
            raise ProviderUnavailableError("Mem0 storage exists but is not open, so nothing was forgotten")
        return
    _host.forget(tenant, agent, person, everything=everything)


def stuck(tenant):
    """What waits for a person: charges nobody could confirm, and turns that may or may not have been saved."""
    host = _open_host()
    return {"charges": host.providers.of(tenant).unclear() if host.providers else [],
            "turns": [t for t in host.deliveries.parked() if t["tenant"] == tenant]}


def accept_charge(tenant, charge):
    """Counts the unclear charge in full, so this client's memory runs again."""
    _open_host().providers.of(tenant).hold(charge)


def retry_turn(tenant, seq):
    """Sends a parked turn again. It may be paid for twice."""
    host = _open_host()
    return host.deliveries.retry_parked(seq, tenant)


def _open_host():
    if _host is None:
        raise ProviderUnavailableError("Mem0 is not running here")
    return _host
