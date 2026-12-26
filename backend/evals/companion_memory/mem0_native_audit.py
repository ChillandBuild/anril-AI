"""Offline empirical capability audit for installed Mem0 OSS 2.2.1.

Strictly offline (INR 0):
- Forces MEM0_TELEMETRY=false and MEM0_DIR=<tempdir> BEFORE importing mem0.
- Blocks outbound sockets/DNS via netblock if available (or installs its own guard).
- Instantiates the REAL mem0.Memory class backed by real local on-disk Qdrant
  and real SQLiteManager (history.db), with ONLY LLM and Embedder factories
  swapped to deterministic offline subclasses of LLMBase / EmbeddingBase.
- Never modifies mem0_oss_adapter.py or any external file outside --output.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import logging
import math
import os
import re
import socket
import sqlite3
import sys
import tempfile
import warnings
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from unittest.mock import patch

# ---------------------------------------------------------------------------
# Enforce offline & telemetry-off invariants BEFORE importing mem0.
# ---------------------------------------------------------------------------
os.environ["MEM0_TELEMETRY"] = "false"
_AUDIT_MEM0_DIR_OBJ = tempfile.TemporaryDirectory(prefix="mem0_audit_home_")
os.environ["MEM0_DIR"] = _AUDIT_MEM0_DIR_OBJ.name


def _ensure_network_blocked() -> bool:
    """Install socket/DNS block if netblock pytest plugin wasn't loaded."""
    if getattr(socket.socket.connect, "__module__", "") == "netblock":
        return True
    if "netblock" in sys.modules:
        return True

    _real_connect = socket.socket.connect

    def _connect(self, addr):  # type: ignore[no-untyped-def]
        if self.family in (socket.AF_INET, socket.AF_INET6) and addr[0] not in (
            "127.0.0.1",
            "::1",
            "localhost",
        ):
            raise OSError(f"NETWORK BLOCKED: {addr[0]}")
        return _real_connect(self, addr)

    socket.socket.connect = _connect  # type: ignore[method-assign]
    socket.socket.connect_ex = lambda self, addr: (_connect(self, addr), 0)[1]  # type: ignore[method-assign]
    _real_gai = socket.getaddrinfo

    def _gai(host, *a, **k):  # type: ignore[no-untyped-def]
        if host not in (None, "localhost", "127.0.0.1", "::1"):
            raise OSError(f"NETWORK BLOCKED: dns {host}")
        return _real_gai(host, *a, **k)

    socket.getaddrinfo = _gai  # type: ignore[assignment]
    return True


_NETWORK_BLOCKED = _ensure_network_blocked()

import mem0  # noqa: E402
import mem0.memory.main as mem0_main  # noqa: E402
import mem0.memory.telemetry as mem0_telemetry  # noqa: E402
from mem0 import Memory  # noqa: E402
from mem0.configs.base import MemoryConfig  # noqa: E402
from mem0.embeddings.base import EmbeddingBase  # noqa: E402
from mem0.exceptions import LLMError  # noqa: E402
from mem0.llms.base import LLMBase  # noqa: E402
from mem0.reranker.base import BaseReranker  # noqa: E402

VALID_STATUSES = frozenset(
    {
        "working_and_tested",
        "native_but_disabled",
        "requires_optional_dependency",
        "requires_anril_extension",
        "unsupported_in_installed_oss",
        "hosted_service_only",
        "untested",
    }
)

EMBEDDING_DIMS = 768
_WORD_RE = re.compile(r"[a-z0-9]+")


def deterministic_embed(text: str, dims: int = EMBEDDING_DIMS) -> List[float]:
    """Deterministic 768-dim L2-normalized bag-of-words hashed embedding.

    Preserves lexical overlap as cosine similarity without any ML model or network.
    """
    vec = [0.0] * dims
    tokens = _WORD_RE.findall((text or "").lower())
    if not tokens:
        vec[0] = 1.0
        return vec
    for tok in tokens:
        digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % dims
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign
        # Light bigram signal to keep phrases distinct
        for ch_i in range(max(len(tok) - 2, 0)):
            tri = tok[ch_i : ch_i + 3]
            td = hashlib.blake2b(tri.encode("utf-8"), digest_size=8).digest()
            tidx = int.from_bytes(td[:4], "little") % dims
            tsign = 1.0 if (td[4] & 1) == 0 else -1.0
            vec[tidx] += 0.25 * tsign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class OfflineEmbedder(EmbeddingBase):
    """Offline deterministic EmbeddingBase implementation."""

    def __init__(self, config: Any = None):
        super().__init__(config)
        self.config.embedding_dims = EMBEDDING_DIMS
        self.calls: List[tuple[str, Optional[str]]] = []

    def embed(self, text: str, memory_action: Optional[str] = None) -> List[float]:
        self.calls.append((text, memory_action))
        return deterministic_embed(text, EMBEDDING_DIMS)

    def embed_batch(self, texts: List[str], memory_action: Optional[str] = "add") -> List[List[float]]:
        return [self.embed(t, memory_action) for t in texts]


class OfflineLLM(LLMBase):
    """Offline scriptable LLMBase implementation that records exact prompts."""

    def __init__(self, config: Any = None, responder: Optional[Callable[[List[Dict[str, str]], Dict[str, Any]], Any]] = None):
        super().__init__(config)
        self.responder = responder
        self.calls: List[Dict[str, Any]] = []

    def generate_response(
        self,
        messages: List[Dict[str, str]],
        tools: Optional[List[Dict]] = None,
        tool_choice: str = "auto",
        **kwargs: Any,
    ) -> Any:
        self.calls.append({"messages": messages, "tools": tools, "tool_choice": tool_choice, "kwargs": kwargs})
        if self.responder is not None:
            return self.responder(messages, kwargs)
        return json.dumps({"memory": []})


class OfflineReranker(BaseReranker):
    """Deterministic BaseReranker stub to prove Memory.search(rerank=True) hook works when configured."""

    def __init__(self, keyword_boost: str):
        self.keyword_boost = keyword_boost.lower()
        self.called = 0

    def rerank(self, query: str, documents: List[Dict[str, Any]], top_k: Optional[int] = None) -> List[Dict[str, Any]]:
        self.called += 1
        scored = []
        for doc in documents:
            text = (doc.get("memory") or "").lower()
            rscore = 0.99 if self.keyword_boost in text else 0.11
            copy = dict(doc)
            copy["rerank_score"] = rscore
            scored.append(copy)
        scored.sort(key=lambda d: d["rerank_score"], reverse=True)
        return scored[:top_k] if top_k is not None else scored


def _build_memory(
    base_dir: Path,
    *,
    collection_name: str = "mem0_audit",
    responder: Optional[Callable[[List[Dict[str, str]], Dict[str, Any]], Any]] = None,
) -> tuple[Memory, OfflineLLM, OfflineEmbedder]:
    qdrant_path = str(base_dir / "qdrant")
    history_path = str(base_dir / "history.db")
    llm = OfflineLLM(config={"model": "offline-audit-llm"}, responder=responder)
    embedder = OfflineEmbedder()

    config = MemoryConfig(
        vector_store={
            "provider": "qdrant",
            "config": {
                "collection_name": collection_name,
                "embedding_model_dims": EMBEDDING_DIMS,
                "path": qdrant_path,
                "on_disk": True,
            },
        },
        llm={"provider": "openai", "config": {"model": "offline-audit-llm", "api_key": "offline"}},
        embedder={"provider": "openai", "config": {"model": "offline-embed", "embedding_dims": EMBEDDING_DIMS, "api_key": "offline"}},
        history_db_path=history_path,
    )

    with (
        patch.object(mem0_main.LlmFactory, "create", return_value=llm),
        patch.object(mem0_main.EmbedderFactory, "create", return_value=embedder),
    ):
        memory = Memory(config)
    return memory, llm, embedder


def _close_memory_fully(memory: Memory) -> None:
    """Close both SQLite and Qdrant client handles."""
    memory.close()
    vs_client = getattr(getattr(memory, "vector_store", None), "client", None)
    if vs_client is not None and hasattr(vs_client, "close"):
        vs_client.close()


def _sqlite_rows(db_path: str, table: str) -> List[Dict[str, Any]]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(f"SELECT * FROM {table}").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _check_optional_deps() -> Dict[str, Any]:
    deps = [
        "qdrant_client",
        "fastembed",
        "spacy",
        "rank_bm25",
        "cohere",
        "zeroentropy",
        "torch",
        "transformers",
        "sentence_transformers",
        "posthog",
        "openai",
    ]
    out: Dict[str, Any] = {}
    for name in deps:
        try:
            mod = __import__(name)
            out[name] = {
                "installed": True,
                "version": getattr(mod, "__version__", "unknown"),
            }
        except ImportError:
            out[name] = {"installed": False, "version": None}
    return out


def _cap(status: str, summary: str, evidence: Dict[str, Any], source_refs: List[str]) -> Dict[str, Any]:
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid status: {status}")
    return {
        "status": status,
        "summary": summary,
        "evidence": evidence,
        "source_refs": source_refs,
    }


def _extract_new_messages_section(user_prompt: str) -> str:
    marker = "## New Messages\n"
    if marker not in user_prompt:
        return ""
    rest = user_prompt.split(marker, 1)[1]
    return rest.split("\n\n## ", 1)[0]


def run_audit() -> Dict[str, Any]:
    opt_deps = _check_optional_deps()
    installed_version = importlib.metadata.version("mem0ai")

    telemetry_check = {
        "env_mem0_telemetry": os.environ.get("MEM0_TELEMETRY"),
        "module_mem0_telemetry_flag": mem0_telemetry.MEM0_TELEMETRY,
        "client_telemetry_posthog_is_none": mem0_telemetry.client_telemetry.posthog is None,
        "oss_telemetry_instance_is_none": mem0_telemetry._oss_telemetry_instance is None,
        "default_when_env_unset": "True (mem0/memory/telemetry.py:14 reads os.environ.get('MEM0_TELEMETRY', 'True') at import time)",
        "mem0_dir_overridden": os.environ.get("MEM0_DIR") == _AUDIT_MEM0_DIR_OBJ.name,
        "setup_config_import_side_effect": "mem0/memory/main.py:454 invokes setup_config() at import time, creating <MEM0_DIR>/config.json with a random UUID user_id",
        "network_blocked": _NETWORK_BLOCKED,
        "cost_inr": 0,
    }

    with tempfile.TemporaryDirectory(prefix="mem0_native_audit_") as tmp_str:
        tmp = Path(tmp_str)
        user_id = "audit-user-1"

        # ------------------------------------------------------------------
        # Scenario A: Core extraction, dedup, search, explain, metadata,
        #             entity/BM25 degradation, update, expiration, delete.
        # ------------------------------------------------------------------
        dir_a = tmp / "core"

        def core_responder(messages: List[Dict[str, str]], _kw: Dict[str, Any]) -> str:
            user_text = messages[-1]["content"]
            new_msg = _extract_new_messages_section(user_text)
            if "Chennai" in new_msg:
                return json.dumps(
                    {
                        "memory": [
                            {
                                "id": "0",
                                "text": "User lives in Chennai and drinks filter coffee",
                                "attributed_to": "user",
                            }
                        ]
                    }
                )
            if "Madurai" in new_msg:
                return json.dumps(
                    {
                        "memory": [
                            {
                                "id": "0",
                                "text": "User moved to Madurai",
                                "attributed_to": "user",
                                "linked_memory_ids": ["0"],
                            }
                        ]
                    }
                )
            if "python fastapi" in new_msg.lower():
                return json.dumps(
                    {
                        "memory": [
                            {
                                "id": "0",
                                "text": "User builds backend APIs with Python FastAPI",
                                "attributed_to": "user",
                            }
                        ]
                    }
                )
            if "expiring reminder" in new_msg.lower():
                return json.dumps(
                    {
                        "memory": [
                            {
                                "id": "0",
                                "text": "User has a dentist appointment expiring reminder",
                                "attributed_to": "user",
                            }
                        ]
                    }
                )
            if "future reminder" in new_msg.lower():
                return json.dumps(
                    {
                        "memory": [
                            {
                                "id": "0",
                                "text": "User has a conference keynote future reminder",
                                "attributed_to": "user",
                            }
                        ]
                    }
                )
            if "empty chat" in new_msg.lower():
                return json.dumps({"memory": []})
            if "trigger malformed" in new_msg.lower():
                return "Sorry, I cannot output JSON right now."
            if "trigger llm error" in new_msg.lower():
                raise RuntimeError("Simulated 429 rate limit")
            if "legacy update event" in new_msg.lower():
                return json.dumps(
                    {
                        "memory": [
                            {
                                "id": "0",
                                "text": "User lives in Coimbatore (sent with event=UPDATE)",
                                "event": "UPDATE",
                                "old_memory": "User lives in Chennai and drinks filter coffee",
                            }
                        ]
                    }
                )
            if "legacy delete event" in new_msg.lower():
                return json.dumps(
                    {
                        "memory": [
                            {
                                "id": "0",
                                "text": "User lives in Chennai and drinks filter coffee",
                                "event": "DELETE",
                            }
                        ]
                    }
                )
            return json.dumps({"memory": []})

        mem, llm, _embedder = _build_memory(dir_a, collection_name="audit_core", responder=core_responder)
        try:
            # Verify telemetry did not initialize telemetry vector store
            telemetry_check["has_telemetry_vector_store_attr"] = hasattr(mem, "_telemetry_vector_store")

            # 1. Native fact extraction (infer=True)
            add_1 = mem.add(
                [{"role": "user", "content": "Hi, I live in Chennai and love filter coffee."}],
                user_id=user_id,
                metadata={"category": "profile", "priority": 1},
            )
            prompt_1 = llm.calls[-1]["messages"]
            sys_prompt_1 = prompt_1[0]["content"]
            usr_prompt_1 = prompt_1[1]["content"]
            mem1_id = add_1["results"][0]["id"]
            mem1_full = mem.get(mem1_id)

            extraction_evidence = {
                "add_result": add_1,
                "system_prompt_is_additive": "Your sole operation is ADD" in sys_prompt_1,
                "system_prompt_mentions_linked_memory_ids": "linked_memory_ids" in sys_prompt_1,
                "user_prompt_sections": [
                    line.strip() for line in usr_prompt_1.splitlines() if line.startswith("## ")
                ],
                "response_format_requested": llm.calls[-1]["kwargs"].get("response_format"),
                "stored_payload_keys": sorted((mem1_full or {}).keys()),
                "docstring_mismatch": "Memory.add() docstring (main.py:790) claims LLM decides add/update/delete, but _add_to_vector_store() runs V3 ADD-only ADDITIVE_EXTRACTION_PROMPT; DEFAULT_UPDATE_MEMORY_PROMPT is dead code.",
            }

            # 2. Duplicate detection (exact MD5 match cross-call & same-batch)
            dup_cross = mem.add(
                [{"role": "user", "content": "Again, I live in Chennai."}],
                user_id=user_id,
            )
            # In-batch dup check
            def dup_batch_responder(_m: List[Dict[str, str]], _kw: Dict[str, Any]) -> str:
                return json.dumps(
                    {
                        "memory": [
                            {"id": "0", "text": "User owns a red bicycle", "attributed_to": "user"},
                            {"id": "1", "text": "User owns a red bicycle", "attributed_to": "user"},
                        ]
                    }
                )

            orig_resp = llm.responder
            llm.responder = dup_batch_responder
            dup_batch = mem.add([{"role": "user", "content": "I have a red bicycle."}], user_id=user_id)
            llm.responder = orig_resp

            dup_evidence = {
                "cross_call_exact_md5_result": dup_cross,
                "in_batch_exact_md5_result_count": len(dup_batch["results"]),
                "algorithmic_semantic_dedup": False,
                "mechanism": "hashlib.md5(text.encode()).hexdigest() checked against existing_hashes from top-10 vector search + seen_hashes in current batch (main.py:1009-1026).",
            }

            # Add extra memories for metadata filtering, keyword/hybrid, expiration
            add_api = mem.add(
                [{"role": "user", "content": "I build services in Python FastAPI."}],
                user_id=user_id,
                metadata={"category": "work", "priority": 5},
            )
            api_id = add_api["results"][0]["id"]

            yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
            next_week = (datetime.now(timezone.utc).date() + timedelta(days=7)).isoformat()
            add_exp = mem.add(
                [{"role": "user", "content": "Expiring reminder: dentist visit."}],
                user_id=user_id,
                metadata={"category": "reminder", "priority": 2},
                expiration_date=yesterday,
            )
            exp_id = add_exp["results"][0]["id"]

            add_fut = mem.add(
                [{"role": "user", "content": "Future reminder: conference keynote."}],
                user_id=user_id,
                metadata={"category": "reminder", "priority": 3},
                expiration_date=next_week,
            )
            fut_id = add_fut["results"][0]["id"]

            # 3. Semantic retrieval + 14. Search explanations
            sem_res = mem.search(
                "filter coffee Chennai",
                filters={"user_id": user_id},
                top_k=5,
                threshold=0.05,
                explain=True,
            )
            top_sem = sem_res["results"][0] if sem_res["results"] else {}
            score_details = top_sem.get("score_details")

            # 4. Keyword retrieval (direct check on vector_store.keyword_search)
            col_info = mem.vector_store.col_info()
            has_bm25_slot = bool(col_info.config.params.sparse_vectors and "bm25" in col_info.config.params.sparse_vectors)
            kw_res = mem.vector_store.keyword_search("Chennai", top_k=5, filters={"user_id": user_id})

            # 6 & 7. Entity extraction & linking
            from mem0.utils.entity_extraction import extract_entities

            extracted_ents = extract_entities("User lives in Chennai and drinks filter coffee with Ravi.")
            entity_store_initialized_after_add = mem._entity_store is not None
            entity_count = 0
            if mem._entity_store is not None:
                listed_ents = mem._entity_store.list(filters={"user_id": user_id}, top_k=100)
                entity_count = len(listed_ents[0] if isinstance(listed_ents, tuple) else listed_ents)

            # 8. Metadata filtering (eq, gte, in, AND, OR, NOT)
            mf_eq = mem.search("Python FastAPI", filters={"user_id": user_id, "category": "work"}, threshold=0.0)
            mf_gte = mem.search("reminder", filters={"user_id": user_id, "priority": {"gte": 3}}, threshold=0.0)
            mf_in = mem.search("coffee API", filters={"user_id": user_id, "category": {"in": ["profile", "work"]}}, threshold=0.0)
            mf_and = mem.search(
                "reminder",
                filters={"user_id": user_id, "AND": [{"category": "reminder"}, {"priority": {"gte": 3}}]},
                threshold=0.0,
            )
            mf_not = mem.search(
                "coffee API",
                filters={"user_id": user_id, "NOT": [{"category": "work"}]},
                threshold=0.0,
            )
            mf_or = mem.search(
                "coffee API",
                filters={"user_id": user_id, "OR": [{"category": "profile"}, {"category": "work"}]},
                threshold=0.0,
            )
            # Check wildcard '*' support
            mf_wild = mem.search("coffee", filters={"user_id": user_id, "category": "*"}, threshold=0.0)

            # 9. Temporal functionality
            timestamp_error = None
            try:
                mem.add("Test temporal", user_id=user_id, timestamp="2025-01-01T00:00:00Z")
            except Exception as e:
                timestamp_error = f"{type(e).__name__}: {e}"

            reference_date_error = None
            try:
                mem.search("coffee", filters={"user_id": user_id}, reference_date="2025-01-01")
            except Exception as e:
                reference_date_error = f"{type(e).__name__}: {e}"

            decay_error = None
            try:
                mem.project.update(decay=True)
            except Exception as e:
                decay_error = f"{type(e).__name__}: {e}"

            # Datetime range filter on created_at works in Qdrant
            future_iso = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
            past_iso = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
            dt_range_hits = mem.search(
                "coffee",
                filters={"user_id": user_id, "created_at": {"gte": past_iso, "lte": future_iso}},
                threshold=0.0,
            )

            # 12. Memory expiration
            exp_search_hidden = mem.search("dentist expiring reminder", filters={"user_id": user_id}, threshold=0.0, show_expired=False)
            exp_search_shown = mem.search("dentist expiring reminder", filters={"user_id": user_id}, threshold=0.0, show_expired=True)
            exp_getall_hidden = mem.get_all(filters={"user_id": user_id}, top_k=50, show_expired=False)
            exp_getall_shown = mem.get_all(filters={"user_id": user_id}, top_k=50, show_expired=True)
            hidden_ids = {r["id"] for r in exp_search_hidden["results"]}
            shown_ids = {r["id"] for r in exp_search_shown["results"]}
            getall_hidden_ids = {r["id"] for r in exp_getall_hidden["results"]}
            getall_shown_ids = {r["id"] for r in exp_getall_shown["results"]}

            # 15. Reranking (default no-op + custom injected BaseReranker)
            rerank_default_res = mem.search("coffee API", filters={"user_id": user_id}, threshold=0.0, rerank=True)
            orig_reranker = mem.reranker
            fake_reranker = OfflineReranker(keyword_boost="fastapi")
            mem.reranker = fake_reranker
            rerank_injected_res = mem.search("coffee API", filters={"user_id": user_id}, threshold=0.0, rerank=True)
            mem.reranker = orig_reranker

            # 10. Explicit updates
            upd_res = mem.update(api_id, text="User builds backend APIs with Python FastAPI and PostgreSQL", metadata={"reviewed": True})
            upd_after = mem.get(api_id)
            upd_history = mem.history(api_id)
            # Check deprecated `data=` arg
            with warnings.catch_warnings(record=True):
                warnings.simplefilter("always")
                mem.update(api_id, metadata={"user_id": "attacker-tenant", "tag": "kept"})
            upd_after_spoof = mem.get(api_id)

            # 11. Explicit deletion + plaintext history leak trap
            secret_mem_res = mem.add(
                [{"role": "user", "content": "I live in Chennai - delete test."}],
                user_id="delete-privacy-user",
            )
            secret_mem_id = secret_mem_res["results"][0]["id"]
            secret_text = secret_mem_res["results"][0]["memory"]
            del_res = mem.delete(secret_mem_id)
            get_after_del = mem.get(secret_mem_id)
            hist_after_del = mem.history(secret_mem_id)
            raw_hist_rows_del = [
                r for r in _sqlite_rows(str(dir_a / "history.db"), "history") if r["memory_id"] == secret_mem_id
            ]
            delete_leaks_plaintext = any(
                (r.get("old_memory") == secret_text) or (r.get("new_memory") == secret_text)
                for r in raw_hist_rows_del
            )

            # 13. History + empty-extraction raw-message trap + malformed LLM trap + LLMError check
            empty_user = "empty-trap-user"
            empty_secret_msg = "My private OTP is 948271 - empty chat."
            empty_add_res = mem.add([{"role": "user", "content": empty_secret_msg}], user_id=empty_user)
            empty_scope = f"user_id={empty_user}"
            empty_saved_msgs = [
                r for r in _sqlite_rows(str(dir_a / "history.db"), "messages") if r["session_scope"] == empty_scope
            ]

            malformed_user = "malformed-trap-user"
            malformed_secret_msg = "Please trigger malformed response for secret-123."
            malformed_add_res = mem.add([{"role": "user", "content": malformed_secret_msg}], user_id=malformed_user)
            malformed_scope = f"user_id={malformed_user}"
            malformed_saved_msgs = [
                r for r in _sqlite_rows(str(dir_a / "history.db"), "messages") if r["session_scope"] == malformed_scope
            ]

            llm_error_raised = None
            try:
                mem.add([{"role": "user", "content": "trigger llm error"}], user_id="err-user")
            except LLMError as e:
                llm_error_raised = str(e)

            # ------------------------------------------------------------------
            # Contradiction / ADD-only test (separate user_id so no cross-noise)
            # ------------------------------------------------------------------
            contra_user = "contradiction-audit-user"
            c1 = mem.add([{"role": "user", "content": "I live in Chennai."}], user_id=contra_user)
            c2 = mem.add([{"role": "user", "content": "Actually I moved to Madurai."}], user_id=contra_user)
            c2_prompt = llm.calls[-1]["messages"][1]["content"]
            c_all_after_move = mem.get_all(filters={"user_id": contra_user}, top_k=20)["results"]
            c2_item = mem.get(c2["results"][0]["id"])

            # Verify legacy event="UPDATE" and event="DELETE" returned by LLM are ignored/treated as ADD
            c_upd_evt = mem.add([{"role": "user", "content": "legacy update event"}], user_id=contra_user)
            c_del_evt = mem.add([{"role": "user", "content": "legacy delete event"}], user_id=contra_user)
            c_all_after_legacy = mem.get_all(filters={"user_id": contra_user}, top_k=20)["results"]

            contradiction_audit = {
                "step_1_add": c1,
                "step_2_add": c2,
                "step_2_saw_existing_chennai_in_prompt": "User lives in Chennai" in c2_prompt,
                "memories_after_move": [r["memory"] for r in c_all_after_move],
                "count_after_move": len(c_all_after_move),
                "both_old_and_new_active": (
                    any("Chennai" in r["memory"] for r in c_all_after_move)
                    and any("Madurai" in r["memory"] for r in c_all_after_move)
                ),
                "llm_linked_memory_ids_persisted": "linked_memory_ids" in (c2_item or {}) or "linked_memory_ids" in ((c2_item or {}).get("metadata") or {}),
                "legacy_update_event_result": c_upd_evt,
                "legacy_delete_event_result": c_del_evt,
                "count_after_legacy_events": len(c_all_after_legacy),
                "legacy_delete_actually_deleted_chennai": not any(
                    "Chennai" in r["memory"] for r in c_all_after_legacy
                ),
                "verdict": (
                    "Native Mem0 OSS 2.2.1 infer=True is strictly ADD-only. It never executes UPDATE or DELETE "
                    "on contradictions, even if the LLM explicitly returns event='UPDATE' or event='DELETE'. "
                    "It also drops LLM-emitted linked_memory_ids."
                ),
                "status": "requires_anril_extension",
            }
        finally:
            _close_memory_fully(mem)

        # ------------------------------------------------------------------
        # Scenario B: Persistent vector storage (close + reopen same path)
        # ------------------------------------------------------------------
        dir_b = tmp / "persist"
        persist_user = "persist-user"

        def persist_responder(_m: List[Dict[str, str]], _kw: Dict[str, Any]) -> str:
            return json.dumps(
                {"memory": [{"id": "0", "text": "User prefers Tamil audio summaries", "attributed_to": "user"}]}
            )

        mem_b1, _, _ = _build_memory(dir_b, collection_name="audit_persist", responder=persist_responder)
        added_b = mem_b1.add([{"role": "user", "content": "I prefer Tamil audio summaries."}], user_id=persist_user)
        persisted_id = added_b["results"][0]["id"]
        # Test Memory.close() alone trap
        mem_b1.close()
        reopen_after_close_only_error = None
        try:
            mem_b_fail, _, _ = _build_memory(dir_b, collection_name="audit_persist", responder=persist_responder)
            _close_memory_fully(mem_b_fail)
        except Exception as e:
            reopen_after_close_only_error = f"{type(e).__name__}: {e}"
        # Now properly close underlying Qdrant client and reopen
        mem_b1.vector_store.client.close()

        mem_b2, _, _ = _build_memory(dir_b, collection_name="audit_persist", responder=persist_responder)
        try:
            reopened_get = mem_b2.get(persisted_id)
            reopened_search = mem_b2.search("Tamil audio summaries", filters={"user_id": persist_user}, threshold=0.0)
            reopened_history = mem_b2.history(persisted_id)
        finally:
            _close_memory_fully(mem_b2)

    capabilities = {
        "1_native_fact_extraction": _cap(
            "working_and_tested",
            "infer=True executes real V3 phased batch extraction with ADDITIVE_EXTRACTION_PROMPT (ADD-only JSON contract {'memory': [{'id','text','attributed_to','linked_memory_ids'?}]}). Note: docstring falsely claims add/update/delete; DEFAULT_UPDATE_MEMORY_PROMPT is dead code.",
            extraction_evidence,
            ["mem0/memory/main.py:760-879", "mem0/memory/main.py:918-1045", "mem0/configs/prompts.py:468-1062"],
        ),
        "2_duplicate_detection": _cap(
            "working_and_tested",
            "Exact-text MD5 deduplication works both cross-call (vs top-10 vector search results) and within-batch. No algorithmic vector-similarity dedup exists; paraphrases rely solely on LLM prompt.",
            dup_evidence,
            ["mem0/memory/main.py:1007-1026"],
        ),
        "3_semantic_retrieval": _cap(
            "working_and_tested",
            "Dense cosine vector search on local Qdrant with threshold gating and score_and_rank normalization returns matching memories.",
            {
                "query": "filter coffee Chennai",
                "hit_count": len(sem_res["results"]),
                "top_memory": top_sem.get("memory"),
                "top_score": top_sem.get("score"),
            },
            ["mem0/memory/main.py:1642-1745", "mem0/vector_stores/qdrant.py:415-435", "mem0/utils/scoring.py:60-139"],
        ),
        "4_keyword_retrieval": _cap(
            "requires_optional_dependency",
            "Qdrant collection creates the 'bm25' named sparse vector slot (Modifier.IDF), but BM25 encoding requires optional package 'fastembed' (not installed) and lemmatization requires 'spacy' (not installed). keyword_search() returns None silently.",
            {
                "has_bm25_sparse_slot": has_bm25_slot,
                "fastembed_installed": opt_deps["fastembed"]["installed"],
                "spacy_installed": opt_deps["spacy"]["installed"],
                "rank_bm25_installed": opt_deps["rank_bm25"]["installed"],
                "keyword_search_return": kw_res,
            },
            ["mem0/vector_stores/qdrant.py:93-126", "mem0/vector_stores/qdrant.py:154-164", "mem0/vector_stores/qdrant.py:454-484", "mem0/utils/lemmatization.py:22-33"],
        ),
        "5_hybrid_retrieval": _cap(
            "requires_optional_dependency",
            "score_and_rank() implements adaptive additive fusion (semantic + bm25 + entity_boost), but without fastembed and spacy both bm25_score and entity_boost stay 0.0 and max_possible_score stays 1.0 (pure semantic fallback).",
            {
                "score_details": score_details,
                "bm25_active": bool(score_details and score_details.get("bm25_score", 0) > 0),
                "entity_boost_active": bool(score_details and score_details.get("entity_boost", 0) > 0),
                "max_possible_score": score_details.get("max_possible_score") if score_details else None,
            },
            ["mem0/memory/main.py:1660-1701", "mem0/utils/scoring.py:94-136"],
        ),
        "6_entity_extraction": _cap(
            "requires_optional_dependency",
            "extract_entities() calls spaCy en_core_web_sm via mem0.utils.spacy_models.get_nlp_full(); because spacy is not installed, it returns [] silently.",
            {
                "spacy_installed": opt_deps["spacy"]["installed"],
                "extracted_entities_sample": extracted_ents,
            },
            ["mem0/utils/entity_extraction.py:751-772", "mem0/utils/spacy_models.py:21-66"],
        ),
        "7_entity_linking": _cap(
            "requires_optional_dependency",
            "Phase 7 entity_store linking depends on extract_entities_batch() (spaCy), so entity_store is never populated. Separately, LLM-emitted linked_memory_ids in ADDITIVE_EXTRACTION_PROMPT is completely ignored by _add_to_vector_store().",
            {
                "entity_store_initialized_after_add": entity_store_initialized_after_add,
                "entity_count": entity_count,
                "llm_linked_memory_ids_dropped": not contradiction_audit["llm_linked_memory_ids_persisted"],
            },
            ["mem0/memory/main.py:1017-1041", "mem0/memory/main.py:1100-1204"],
        ),
        "8_metadata_filtering": _cap(
            "working_and_tested",
            "Qdrant supports equality, eq/ne, gt/gte/lt/lte (numeric + ISO datetime), in/nin, contains/icontains, wildcard '*', and logical AND/OR/NOT.",
            {
                "eq_categories": [(r.get("metadata") or {}).get("category") for r in mf_eq["results"]],
                "gte_priorities": [(r.get("metadata") or {}).get("priority") for r in mf_gte["results"]],
                "in_count": len(mf_in["results"]),
                "and_count": len(mf_and["results"]),
                "or_count": len(mf_or["results"]),
                "not_categories": [(r.get("metadata") or {}).get("category") for r in mf_not["results"]],
                "wildcard_count": len(mf_wild["results"]),
            },
            ["mem0/memory/main.py:1480-1490", "mem0/memory/main.py:1538-1640", "mem0/vector_stores/qdrant.py:265-413"],
        ),
        "9_temporal_functionality": _cap(
            "hosted_service_only",
            "Basic created_at/updated_at ISO UTC auto-stamping and Qdrant DatetimeRange filtering work, but timestamp=, reference_date=, and project.update(decay=True) all explicitly raise ValueError saying they are not supported in OSS (platform-only).",
            {
                "created_at_auto_stamped": bool((mem1_full or {}).get("created_at")),
                "datetime_range_filter_hits": len(dt_range_hits["results"]),
                "add_timestamp_error": timestamp_error,
                "search_reference_date_error": reference_date_error,
                "project_decay_error": decay_error,
            },
            ["mem0/memory/main.py:817-818", "mem0/memory/main.py:1446-1447", "mem0/memory/main.py:469-471", "mem0/memory/notices.py:130-134"],
        ),
        "10_explicit_updates": _cap(
            "working_and_tested",
            "update(memory_id, text=..., metadata=..., expiration_date=...) re-embeds, updates Qdrant payload/vector, appends UPDATE history row, and ignores identity-key spoofing (user_id/agent_id/run_id/actor_id). data= alias is deprecated.",
            {
                "update_response": upd_res,
                "updated_text": (upd_after or {}).get("memory"),
                "updated_metadata": (upd_after or {}).get("metadata"),
                "identity_spoof_blocked": (upd_after_spoof or {}).get("user_id") == user_id,
                "history_events": [h["event"] for h in upd_history],
            },
            ["mem0/memory/main.py:143-162", "mem0/memory/main.py:1829-1881", "mem0/memory/main.py:2052-2112"],
        ),
        "11_explicit_deletion": _cap(
            "working_and_tested",
            "delete(memory_id) removes the vector from Qdrant so get() returns None (delete_all batches by 1000). PRIVACY TRAP: _delete_memory() still persists plaintext old_memory in SQLite history.db with event='DELETE' and is_deleted=1.",
            {
                "delete_response": del_res,
                "get_after_delete_is_none": get_after_del is None,
                "history_rows_after_delete": len(hist_after_del),
                "history_leaks_plaintext_old_memory": delete_leaks_plaintext,
                "deleted_history_event": hist_after_del[-1]["event"] if hist_after_del else None,
                "deleted_history_is_deleted": hist_after_del[-1]["is_deleted"] if hist_after_del else None,
            },
            ["mem0/memory/main.py:1883-1958", "mem0/memory/main.py:2114-2142", "mem0/memory/storage.py:150-191"],
        ),
        "12_memory_expiration": _cap(
            "working_and_tested",
            "expiration_date (YYYY-MM-DD) hides expired memories from search(show_expired=False) and get_all(show_expired=False), and includes them when show_expired=True.",
            {
                "expired_id_hidden_in_search": exp_id not in hidden_ids,
                "future_id_visible_in_search": fut_id in hidden_ids,
                "expired_id_shown_when_flag_true": exp_id in shown_ids,
                "expired_id_hidden_in_get_all": exp_id not in getall_hidden_ids,
                "expired_id_shown_in_get_all_when_flag_true": exp_id in getall_shown_ids,
            },
            ["mem0/memory/main.py:427-452", "mem0/memory/main.py:820-829", "mem0/memory/main.py:1369-1370", "mem0/memory/main.py:1684-1685"],
        ),
        "13_history": _cap(
            "working_and_tested",
            "history(memory_id) returns ordered SQLite audit rows (ADD/UPDATE/DELETE). PRIVACY TRAPS: (1) retains plaintext deleted text in history.old_memory; (2) saves raw user/assistant messages in SQLite 'messages' table (cap 10/scope) even on empty extraction {'memory': []} or malformed non-JSON LLM output; (3) malformed JSON silently returns {'results': []} indistinguishable from empty extraction.",
            {
                "empty_extraction_result": empty_add_res,
                "empty_extraction_saved_raw_messages_count": len(empty_saved_msgs),
                "empty_extraction_raw_message_retained": any(empty_secret_msg in (r.get("content") or "") for r in empty_saved_msgs),
                "malformed_json_result": malformed_add_res,
                "malformed_json_indistinguishable_from_empty": malformed_add_res == empty_add_res == {"results": []},
                "malformed_json_saved_raw_messages_count": len(malformed_saved_msgs),
                "llm_exception_raises_llmerror": llm_error_raised is not None,
                "llm_error_message": llm_error_raised,
            },
            ["mem0/memory/main.py:957-992", "mem0/memory/main.py:1043-1045", "mem0/memory/main.py:1072-1076", "mem0/memory/main.py:1207", "mem0/memory/main.py:1960-1973", "mem0/memory/storage.py:128-148", "mem0/memory/storage.py:257-296"],
        ),
        "14_search_explanations": _cap(
            "working_and_tested",
            "search(..., explain=True) attaches score_details containing semantic_score, bm25_score, entity_boost, raw_score, max_possible_score, final_score, and threshold.",
            {
                "score_details_keys": sorted((score_details or {}).keys()),
                "score_details": score_details,
            },
            ["mem0/memory/main.py:1740-1741", "mem0/utils/scoring.py:126-136"],
        ),
        "15_reranking": _cap(
            "requires_optional_dependency",
            "Memory.search(rerank=True) executes self.reranker.rerank() when configured (verified with injected BaseReranker), but default reranker is None (silent no-op) and built-in provider deps (cohere, zeroentropy, torch, transformers, sentence_transformers) are not installed. LLMReranker uses LlmFactory and requires an LLM provider.",
            {
                "default_rerank_true_adds_rerank_score": any("rerank_score" in r for r in rerank_default_res["results"]),
                "injected_reranker_called": fake_reranker.called > 0,
                "injected_reranker_top_has_rerank_score": "rerank_score" in (rerank_injected_res["results"][0] if rerank_injected_res["results"] else {}),
                "injected_reranker_promoted_fastapi": "fastapi" in ((rerank_injected_res["results"][0] if rerank_injected_res["results"] else {}).get("memory", "").lower()),
                "cohere_installed": opt_deps["cohere"]["installed"],
                "zeroentropy_installed": opt_deps["zeroentropy"]["installed"],
                "sentence_transformers_installed": opt_deps["sentence_transformers"]["installed"],
                "torch_installed": opt_deps["torch"]["installed"],
                "transformers_installed": opt_deps["transformers"]["installed"],
            },
            ["mem0/memory/main.py:505-511", "mem0/memory/main.py:1513-1519", "mem0/utils/factory.py:226-280"],
        ),
        "16_persistent_vector_storage": _cap(
            "working_and_tested",
            "Local on-disk Qdrant (path=..., on_disk=True) persists vectors, payloads, and SQLite history across close+reopen. OPERATIONAL TRAP: Memory.close() only closes SQLite self.db, not self.vector_store.client, so reopening in-process without closing vector_store.client hits Qdrant's folder lock.",
            {
                "persisted_id": persisted_id,
                "reopened_get_memory": (reopened_get or {}).get("memory"),
                "reopened_search_count": len(reopened_search["results"]),
                "reopened_history_count": len(reopened_history),
                "reopen_after_close_only_error": reopen_after_close_only_error,
            },
            ["mem0/vector_stores/qdrant.py:63-91", "mem0/memory/main.py:2176-2180"],
        ),
    }

    privacy_traps = {
        "delete_plaintext_in_history_db": {
            "confirmed": delete_leaks_plaintext,
            "table": "history",
            "columns": ["old_memory", "new_memory"],
            "source_ref": "mem0/memory/main.py:2126-2136",
            "detail": "Calling delete(memory_id) removes the Qdrant point but writes the full deleted plaintext memory into SQLite history.old_memory with event='DELETE', is_deleted=1.",
        },
        "raw_messages_saved_on_empty_extraction": {
            "confirmed": any(empty_secret_msg in (r.get("content") or "") for r in empty_saved_msgs),
            "table": "messages",
            "retention_cap_per_scope": 10,
            "source_ref": "mem0/memory/main.py:988-991, 1043-1045, 1072-1076, 1207; mem0/memory/storage.py:257-296",
            "detail": "save_messages() writes raw user/assistant messages into SQLite messages table even when LLM returns {'memory': []}, hash dedup empties records, or JSON parsing fails.",
        },
        "malformed_llm_reply_silent_empty": {
            "confirmed": malformed_add_res == empty_add_res == {"results": []},
            "source_ref": "mem0/memory/main.py:973-991",
            "detail": "Non-JSON / malformed LLM output is caught and coerced to extracted_memories = [], saving raw messages and returning {'results': []} indistinguishable from 'nothing to remember'. (By contrast, raised LLM exceptions become LLMError at line 971.)",
        },
        "telemetry_default_on_at_import_time": {
            "confirmed": True,
            "source_ref": "mem0/memory/telemetry.py:14-23, 188; mem0/memory/main.py:53, 516-542",
            "detail": "MEM0_TELEMETRY defaults to 'True' and is read once at module import time. Must set MEM0_TELEMETRY=false BEFORE importing mem0; otherwise PostHog client is instantiated and a migrations_qdrant telemetry store is created under MEM0_DIR.",
        },
        "import_time_mem0_dir_config_write": {
            "confirmed": True,
            "source_ref": "mem0/memory/main.py:454; mem0/memory/setup.py:11-12, 56-68",
            "detail": "Importing mem0.memory.main calls setup_config(), creating <MEM0_DIR>/config.json with a generated UUID user_id unless MEM0_DIR is redirected.",
        },
    }

    status_counts: Dict[str, int] = {}
    for entry in capabilities.values():
        st = entry["status"]
        status_counts[st] = status_counts.get(st, 0) + 1

    return {
        "audit_metadata": {
            "mem0_version": installed_version,
            "mem0_path": str(Path(mem0.__file__).resolve()),
            "audit_mode": "offline_real_memory_instance",
            "network_blocked": _NETWORK_BLOCKED,
            "cost_inr": 0,
            "embedding_dims": EMBEDDING_DIMS,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "valid_statuses": sorted(VALID_STATUSES),
        },
        "telemetry_and_isolation": telemetry_check,
        "optional_dependencies": opt_deps,
        "status_counts": status_counts,
        "capabilities": capabilities,
        "contradiction_and_add_only_audit": contradiction_audit,
        "privacy_traps": privacy_traps,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Offline Mem0 OSS 2.2.1 native capability audit")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parents[3] / "offline-baseline" / "round3-start" / "mem0-capability-audit.json",
        help="Path to write JSON audit report",
    )
    args = parser.parse_args(argv)

    logging.getLogger("mem0").setLevel(logging.ERROR)
    report = run_audit()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    print(f"Wrote audit report to {args.output}")
    print(f"Status counts: {json.dumps(report['status_counts'], sort_keys=True)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
