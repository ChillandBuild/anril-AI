"""Review and apply of AI model changes to a live character, its settings history, and restore.

Everything goes through AgentConfigStore: a review is its dry run, an apply or a restore is one version-checked
save, and the history is its audit trail. The memory system (engine) is never changed here: moving memories is
the separate migration. Response shapes are those of frontend/lib/configChangesApi.ts.
"""

from __future__ import annotations

from typing import Any, Callable

from . import config_catalog as catalog
from .agent_config import (CHANGE_ACTIONS, Actor, AgentConfig, AgentConfigStore, ConfigError, ConflictError,
                           PermissionDeniedError, _categories_from_dict, _decay_from_dict, _extraction_from_dict,
                           _retrieval_from_dict, build_effective_extraction_instructions)

SUMMARY = ("These changes will affect new conversations in your connected applications. "
           "Existing customer memories will be preserved.")
CONFIG_CHANGED = "Someone changed these settings while you were reviewing. Review again."
WAITING_SAVES_NOTE = "Memory saves already waiting may be written by the new memory writer."
RESTORE_NOTE = ("Restores the saved models, extraction rules, tidy-up, categories, retrieval, decay, "
                "retention and expiration settings from this version. Language and memory engine stay unchanged.")
OLD_MEMORY = ("This character is still on the old memory, so its models can't be changed here. "
              "Its memory has to be moved first.")
MIGRATION_REQUIRED = ("Changing the memory system needs the memories to be moved first, through the separate "
                      "migration. This character keeps its current memory system.")
NOT_READY = "Anril can't run this character with these settings. Ask your Anril admin to check the AI setup."

# response field -> saved setting
FIELDS = {
    "engine": "engine",
    "writer": "writer_model_id",
    "reply": "reply_model_id",
    "fallback": "reply_fallback_chain",
    "weekly_tidy": "weekly_tidy_enabled",
    "memory_extraction": "memory_extraction",
    "memory_categories": "memory_categories",
    "retrieval_config": "retrieval_config",
    "memory_decay": "memory_decay",
    "retention_memory_days": "retention_memory_days",
    "retention_chat_days": "retention_chat_days",
    "memory_expiration_date": "memory_expiration_date",
}
_MODEL_REVIEW_ROWS = ("engine", "writer", "reply", "embedding", "fallback")
_EXTRA_REVIEW_FIELDS = (
    "weekly_tidy",
    "memory_extraction",
    "memory_categories",
    "retrieval_config",
    "memory_decay",
    "retention_memory_days",
    "retention_chat_days",
    "memory_expiration_date",
)
LABELS = {
    "engine": "Memory engine",
    "writer": "Memory writer",
    "reply": "Reply model",
    "embedding": "Embedding (fixed)",
    "fallback": "Fallback",
    "weekly_tidy": "Weekly tidy-up",
    "memory_extraction": "Memory extraction",
    "memory_categories": "Memory categories",
    "retrieval_config": "Retrieval settings",
    "memory_decay": "Ranking decay",
    "retention_memory_days": "Memory retention",
    "retention_chat_days": "Chat retention",
    "memory_expiration_date": "Memory expiration date",
}
ENGINE_NAMES = {"mem0_oss": "Mem0 Native", "card": "Memory Card"}   # the names the other screens use
SPENDING = ("Spending is stopped for your business (a limit was reached or is not set), so this change can't be "
            "applied.")
_ROLE_WORDS = {"reply": "reply model", "writer": "memory writer", "fallback": "fallback model",
               "embedding": "embedding model"}
_BOOKKEEPING = ("config_version", "updated_by", "updated_at", "preset_id", "preset_version")
_PART_OF_WRITER = ("writer_mode", "specialised_writers")
_REJECTED = "agent.config_update_rejected_stale_version"
_ROLE_NAMES = {"system_admin": "Anril", "tenant_owner": "Owner", "tenant_member": "Team member"}

SpendBlock = Callable[[], "tuple[str, ...]"]


class ChangeRefused(Exception):
    """A change that was not saved, with a code for the screen and a sentence for the person."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message

    def detail(self) -> dict:
        return {"code": self.code, "message": self.message}


class EntryNotFound(LookupError):
    """No such history entry for this character."""


def model_name(model_id: str | None) -> str:
    entry = catalog.find_model(model_id)
    return entry.display_name if entry else (model_id or "None")


def engine_name(engine: str | None) -> str:
    return ENGINE_NAMES.get(engine or "", "Unknown memory system")


def _extraction_summary(value: Any) -> tuple[str, str]:
    mc = _extraction_from_dict(value)
    instructions = build_effective_extraction_instructions(mc)
    if not instructions:
        return "default", "Default (balanced)"
    mode_label = "Manual" if mc.mode == "manual" else f"Guided ({mc.detail_level})"
    compact = " ".join(instructions.split())
    preview = compact[:80] + ("..." if len(compact) > 80 else "")
    return ("manual" if mc.mode == "manual" else "guided"), f"{mode_label}: {preview}"


def _named(field: str, value: Any) -> dict:
    if field == "engine":
        return {"id": value, "name": engine_name(value)}
    if field == "fallback":
        chain = list(value or ())
        return {"id": ", ".join(chain) or None, "name": ", ".join(model_name(m) for m in chain) or "None"}
    if field == "weekly_tidy":
        enabled = True if value is None else bool(value)
        return {"id": "enabled" if enabled else "disabled", "name": "Enabled" if enabled else "Disabled"}
    if field == "memory_extraction":
        eid, name = _extraction_summary(value)
        return {"id": eid, "name": name}
    if field == "memory_categories":
        cfg = _categories_from_dict(value)
        if not cfg.enabled:
            return {"id": "off", "name": "Off"}
        custom = len(cfg.custom_categories)
        allowed = len(cfg.allowed_categories)
        parts = ["On"]
        if cfg.auto_classify:
            parts.append("auto-classify")
        if custom:
            parts.append(f"{custom} custom")
        if allowed:
            parts.append(f"{allowed} filter(s)")
        return {"id": "on", "name": ", ".join(parts)}
    if field == "retrieval_config":
        cfg = _retrieval_from_dict(value)
        parts = [f"top {cfg.max_results}", f"min {cfg.min_relevance:.2f}"]
        if cfg.hybrid_enabled:
            parts.append(f"hybrid {round(cfg.hybrid_semantic_weight * 100)}%")
        if cfg.rerank_enabled:
            parts.append("rerank")
        if cfg.cross_language_enabled:
            parts.append("cross-lang")
        if cfg.latest_valid_only:
            parts.append("latest-valid")
        return {"id": "custom", "name": ", ".join(parts)}
    if field == "memory_decay":
        cfg = _decay_from_dict(value)
        if not cfg.enabled:
            return {"id": "off", "name": "Off"}
        return {"id": "on", "name": f"Half-life {cfg.half_life_days}d, floor {cfg.min_decay_floor:.2f}"}
    if field in ("retention_memory_days", "retention_chat_days"):
        return {"id": str(value) if value else None, "name": f"{value} days" if value else "Workspace default"}
    if field == "memory_expiration_date":
        return {"id": value, "name": value or "No fixed date"}
    return {"id": value, "name": model_name(value)}


def _price(field: str, value: Any) -> dict | None:
    if field == "fallback":
        value = value[0] if value and len(value) == 1 else None
    elif field not in ("writer", "reply"):
        return None
    entry = catalog.find_model(value)
    rate = catalog.price_at(entry) if entry else None
    return {"input_per_million_usd": rate[0], "output_per_million_usd": rate[1]} if rate else None


def _differs(field: str, a: dict, b: dict) -> bool:
    key = FIELDS[field]
    if field == "fallback":
        return list(a.get(key) or ()) != list(b.get(key) or ())
    if field == "weekly_tidy":
        return bool(a.get(key, True)) != bool(b.get(key, True))
    if field == "memory_extraction":
        return _extraction_from_dict(a.get(key)).to_dict() != _extraction_from_dict(b.get(key)).to_dict()
    if field == "memory_categories":
        return _categories_from_dict(a.get(key)).to_dict() != _categories_from_dict(b.get(key)).to_dict()
    if field == "retrieval_config":
        return _retrieval_from_dict(a.get(key)).to_dict() != _retrieval_from_dict(b.get(key)).to_dict()
    if field == "memory_decay":
        return _decay_from_dict(a.get(key)).to_dict() != _decay_from_dict(b.get(key)).to_dict()
    return a.get(key) != b.get(key)


def _changed_fields(a: dict, b: dict) -> list[str]:
    return [f for f in FIELDS if _differs(f, a, b)]


def _is_old(cfg: AgentConfig | None) -> bool:
    return cfg is None or cfg.engine in catalog.LEGACY_ENGINES


_NULLABLE_FIELDS = frozenset({"retention_memory_days", "retention_chat_days", "memory_expiration_date"})


def _patch(cfg: AgentConfig, proposed: dict) -> dict:
    """Only what was asked for and differs. Never the engine."""
    now = cfg.to_dict()
    patch: dict[str, Any] = {}
    for field in (
        "writer",
        "reply",
        "fallback",
        "weekly_tidy",
        "memory_extraction",
        "memory_categories",
        "retrieval_config",
        "memory_decay",
        "retention_memory_days",
        "retention_chat_days",
        "memory_expiration_date",
    ):
        key = FIELDS[field]
        if key not in proposed:
            continue
        value = proposed[key]
        if value is None and field not in _NULLABLE_FIELDS:
            continue
        if value is not None:
            if field == "fallback":
                value = list(value)
            elif field == "memory_extraction":
                mc = _extraction_from_dict(value)
                mc.validate()
                value = mc.to_dict()
            elif field == "memory_categories":
                cat = _categories_from_dict(value)
                cat.validate()
                value = cat.to_dict()
            elif field == "retrieval_config":
                ret = _retrieval_from_dict(value)
                ret.validate()
                value = ret.to_dict()
            elif field == "memory_decay":
                dec = _decay_from_dict(value)
                dec.validate()
                value = dec.to_dict()
        if _differs(field, now, {**now, key: value}):
            patch[key] = value
    if "writer_model_id" in patch and (cfg.writer_mode != "single" or cfg.specialised_writers):
        patch.update(writer_mode="single", specialised_writers=None)
    return patch


def _engine_differs(cfg: AgentConfig, proposed: dict) -> bool:
    return proposed.get("engine") is not None and proposed["engine"] != cfg.engine


def _require_editor(actor: Actor, tenant_id: str) -> None:
    if not actor.can_edit_agent(tenant_id):
        raise PermissionDeniedError("You can view these settings, but you can't change them.")


# --- checks -----------------------------------------------------------------


def _model_blockers(settings: dict, policy) -> list[ChangeRefused]:
    """Every model these settings would use: still offered, not blocked, allowed for this client."""
    out: list[ChangeRefused] = []
    if policy is None:
        return [ChangeRefused("not_ready", NOT_READY)]
    reply_chain = list(settings.get("reply_fallback_chain") or ())
    writer_chain = list(settings.get("writer_fallback_chain") or ())
    uses = [("reply", "reply", settings.get("reply_model_id")), ("writer", "writer", settings.get("writer_model_id")),
            *(("reply", "fallback", m) for m in reply_chain), *(("writer", "fallback", m) for m in writer_chain)]
    for role, part, mid in uses:
        entry = catalog.find_model(mid)
        name = f"The {_ROLE_WORDS[part]} {model_name(mid)}"
        allowed = policy.allowed_reply_models if role == "reply" else policy.allowed_writer_models
        if (entry is None or not (entry.can_reply if role == "reply" else entry.can_write)
                or entry.lifecycle_status == "disabled" or (role == "writer" and mid in catalog.RETIRED_WRITERS)):
            out.append(ChangeRefused("model_unavailable", f"{name} is no longer available. Choose another model."))
        elif entry.verification_status == "blocked":
            out.append(ChangeRefused("model_blocked", f"{name} is blocked and can't be used."))
        elif mid not in allowed:
            out.append(ChangeRefused("model_not_allowed", f"{name} isn't allowed for your business."))
    if (reply_chain or writer_chain) and not policy.allow_fallbacks:
        out.append(ChangeRefused("fallback_not_allowed", "Fallback models aren't allowed for your business."))
    if len(set(reply_chain)) != len(reply_chain) or settings.get("reply_model_id") in reply_chain:
        out.append(ChangeRefused("settings_invalid",
                                 "A fallback model can't repeat, or be the same as the reply model."))
    return out


def _reason_blocker(reason: str, settings: dict) -> ChangeRefused:
    """One of the resolver's or the spending check's reasons, in plain words."""
    part, _, rest = reason.partition(":")
    if reason == "memory_system_unavailable":
        return ChangeRefused("memory_unavailable", "Anril's memory service isn't available for this business right "
                                                   "now. Try again later.")
    if part in ("reply", "writer", "embedding"):
        used = model_name(settings.get(f"{part}_model_id"))
        return ChangeRefused("missing_key", f"The key needed for the {_ROLE_WORDS[part]} {used} isn't set up. "
                                            "Ask your Anril admin.")
    if part in ("reply_model_not_allowed", "writer_model_not_allowed"):
        word = _ROLE_WORDS[part.split("_")[0]]
        return ChangeRefused("model_not_allowed", f"The {word} {model_name(rest)} isn't allowed for your business.")
    if part in ("reply_model_blocked", "writer_model_blocked"):
        word = _ROLE_WORDS[part.split("_")[0]]
        return ChangeRefused("model_blocked", f"The {word} {model_name(rest)} is blocked and can't be used.")
    if part in ("writer_model_retired", "writer_model_not_chosen"):
        return ChangeRefused("model_unavailable", "Choose a memory writer that is still available.")
    if part in ("engine_unsupported", "engine_not_allowed", "client_policy_missing"):
        return ChangeRefused("not_ready", NOT_READY)
    if part == "budget_limit_reached":
        return ChangeRefused("spending_block", SPENDING)
    return ChangeRefused("not_ready", NOT_READY)


def _blockers(store: AgentConfigStore, actor: Actor, cfg: AgentConfig, patch: dict,
              spend_block: SpendBlock | None) -> list[ChangeRefused]:
    """Everything that stops this patch today. Saves nothing. Raises ConflictError if cfg is out of date."""
    spend = tuple(spend_block()) if spend_block else ()
    found = _model_blockers({**cfg.to_dict(), **patch}, store.get_policy_internal(cfg.tenant_id))
    if not found:
        try:
            _, eff = store.preview_agent_config_update(cfg.tenant_id, cfg.agent_id, patch, actor,
                                                       expected_version=cfg.config_version)
        except (PermissionDeniedError, ConfigError, ValueError):
            found.append(ChangeRefused("not_ready", NOT_READY))
        else:
            found += [_reason_blocker(r, {**cfg.to_dict(), **patch}) for r in eff.unavailable_reasons]
            if not found and (eff.mode != "release_b" or not eff.dispatch_allowed):
                found.append(ChangeRefused("not_ready", NOT_READY))
    found += [_reason_blocker(r, {}) if r == "memory_system_unavailable" else ChangeRefused("spending_block", SPENDING)
              for r in spend]
    return list({(b.code, b.message): b for b in found}.values())


# --- review and apply -------------------------------------------------------


def review(store: AgentConfigStore, actor: Actor, tenant_id: str, companion: dict, proposed: dict, *,
           business_name: str | None, spend_block: SpendBlock | None = None) -> dict:
    """What applying `proposed` would change, and what stops it. Saves nothing."""
    _require_editor(actor, tenant_id)
    cfg = store.get_agent_config_internal(tenant_id, str(companion["id"]))
    old = _is_old(cfg)
    now = cfg.to_dict() if cfg else {"engine": companion.get("memory_engine") or "card", "writer_model_id": None,
                                     "reply_model_id": companion.get("model"), "reply_fallback_chain": []}
    after = dict(now)
    for k, v in proposed.items():
        if v is not None:
            if k == "memory_extraction":
                mc = _extraction_from_dict(v)
                mc.validate()
                after[k] = mc.to_dict()
            else:
                after[k] = v
    changed = _changed_fields(now, after)
    engine_differs = "engine" in changed
    blockers: list[ChangeRefused] = []
    if old:
        blockers.append(ChangeRefused("not_applicable", OLD_MEMORY))
    if engine_differs:
        blockers.append(ChangeRefused("migration_required", MIGRATION_REQUIRED))
    if not old:
        try:
            blockers += _blockers(store, actor, cfg, _patch(cfg, proposed), spend_block)
        except ConflictError:
            raise ChangeRefused("config_changed", CONFIG_CHANGED) from None

    row_fields = list(_MODEL_REVIEW_ROWS)
    for extra in _EXTRA_REVIEW_FIELDS:
        if extra in changed or proposed.get(FIELDS[extra]) is not None:
            row_fields.append(extra)
    rows = []
    for field in row_fields:
        if field == "embedding":
            mid = now.get("embedding_model_id")
            name = " ".join(w.capitalize() for w in (mid or "None").split("-"))   # it has no catalogue name
            current = {"id": mid, "name": name}
            row = (current, {"id": mid, "name": "Unchanged"}, False, None, None)
        else:
            was, will = now.get(FIELDS[field]), after.get(FIELDS[field])
            row = (_named(field, was), _named(field, will), field in changed, _price(field, was),
                   _price(field, will))
        rows.append(dict(zip(("current", "proposed", "changed", "current_price", "proposed_price"), row),
                         field=field, label=LABELS[field]))

    if engine_differs:
        memory = {"compatible": False, "message": MIGRATION_REQUIRED}
    elif old:
        memory = {"compatible": False, "message": OLD_MEMORY}
    else:
        memory = {"compatible": True, "message": "Saved customer memories stay as they are and work with this change."}
    return {
        "character": {"id": str(companion["id"]), "name": companion.get("name") or ""},
        "business_name": business_name,
        "base_version": cfg.config_version if cfg else 0,
        "summary": SUMMARY,
        "rows": rows,
        "changed": changed,
        "blockers": [b.detail() for b in blockers],
        "can_apply": bool(changed) and not blockers,
        "memory": memory,
        "migration_needed": engine_differs,
        "notes": [WAITING_SAVES_NOTE] if "writer" in changed else [],
    }


def _applied(version: int, changed: list[str], at: str, already: bool) -> dict:
    return {"config_version": version, "changed": changed, "applied_at": at, "already_applied": already}


def _trail(store: AgentConfigStore, actor: Actor, tenant_id: str, agent_id: str) -> list[dict]:
    """This character's saved settings, newest first (no refused edits, nothing without a result)."""
    return [r for r in store.list_audit_events(tenant_id, actor, agent_id=agent_id)
            if r["action"] != _REJECTED and "reply_model_id" in (r["after_redacted"] or {})]


def _already_applied(store: AgentConfigStore, actor: Actor, tenant_id: str, agent_id: str, proposed: dict,
                     base_version: int, origin: str) -> dict | None:
    """The answer to a repeat (double click, lost answer): this person's same change is the last save."""
    cfg = store.get_agent_config_internal(tenant_id, agent_id)
    if _is_old(cfg) or cfg.config_version != base_version + 1 or _patch(cfg, proposed):
        return None
    rows = _trail(store, actor, tenant_id, agent_id)
    if not rows:
        return None
    last = rows[0]
    before, after = last["before_redacted"] or {}, last["after_redacted"]
    if (last["actor_id"] != actor.user_id or last["action"] != CHANGE_ACTIONS.get(origin)
            or after.get("config_version") != cfg.config_version or before.get("config_version") != base_version):
        return None
    changed = _changed_fields(before, after)
    if not changed or any(proposed.get(FIELDS[f]) is None for f in changed):
        return None
    return _applied(cfg.config_version, changed, last["created_at"], True)


def apply(store: AgentConfigStore, actor: Actor, tenant_id: str, companion: dict, proposed: dict, *,
          base_version: int, origin: str, spend_block: SpendBlock | None = None) -> dict:
    """Check everything again, then save the asked-for fields as one new version. The save is the only write."""
    _require_editor(actor, tenant_id)
    agent_id = str(companion["id"])
    cfg = store.get_agent_config_internal(tenant_id, agent_id)
    if _is_old(cfg):
        raise ChangeRefused("not_applicable", OLD_MEMORY)
    if _engine_differs(cfg, proposed):
        raise ChangeRefused("migration_required", MIGRATION_REQUIRED)

    def repeat_or_refuse() -> dict:
        done = _already_applied(store, actor, tenant_id, agent_id, proposed, base_version, origin)
        if done:
            return done
        raise ChangeRefused("config_changed", CONFIG_CHANGED)

    if cfg.config_version != base_version:
        return repeat_or_refuse()
    patch = _patch(cfg, proposed)
    if not patch:
        raise ChangeRefused("nothing_to_change", "These settings are already in use. There is nothing to change.")
    try:
        blockers = _blockers(store, actor, cfg, patch, spend_block)
        if blockers:
            raise blockers[0]
        saved = store.update_agent_config(tenant_id, agent_id, patch, actor, expected_version=base_version,
                                          origin=origin)
    except ConflictError:
        return repeat_or_refuse()
    except (PermissionDeniedError, ConfigError):   # the client's policy changed between the check and the save
        raise ChangeRefused("not_ready", NOT_READY) from None
    return _applied(saved.config_version, _changed_fields(cfg.to_dict(), saved.to_dict()), saved.updated_at, False)


# --- history and restore ----------------------------------------------------


def _origin(row: dict) -> str:
    before, after, action = row["before_redacted"], row["after_redacted"], row["action"]
    if action == "agent.migration_destination_staged" or (before and before.get("engine") != after.get("engine")):
        return "Memory move"
    return {"agent.config_created": "Created", CHANGE_ACTIONS["playground"]: "Playground",
            CHANGE_ACTIONS["restore"]: "Restored"}.get(action, "Character settings")


def _changes(before: dict | None, after: dict) -> list[dict]:
    if not before:
        return []
    out = [{"field": f, "label": LABELS[f], "from": _named(f, before.get(FIELDS[f]))["name"],
            "to": _named(f, after.get(FIELDS[f]))["name"]} for f in _changed_fields(before, after)]
    known = {*FIELDS.values(), *_BOOKKEEPING, *_PART_OF_WRITER}
    if any(before.get(k) != after.get(k) for k in {*before, *after} - known):
        out.append({"field": "other", "label": "Other settings", "from": None, "to": None})
    return out


def _proposal(settings: dict) -> dict:
    return {
        "engine": settings.get("engine"),
        "writer_model_id": settings.get("writer_model_id"),
        "reply_model_id": settings.get("reply_model_id"),
        "reply_fallback_chain": list(settings.get("reply_fallback_chain") or ()),
        "weekly_tidy_enabled": settings.get("weekly_tidy_enabled", True),
        "memory_extraction": _extraction_from_dict(settings.get("memory_extraction")).to_dict(),
        "memory_categories": _categories_from_dict(settings.get("memory_categories")).to_dict(),
        "retrieval_config": _retrieval_from_dict(settings.get("retrieval_config")).to_dict(),
        "memory_decay": _decay_from_dict(settings.get("memory_decay")).to_dict(),
        "retention_memory_days": settings.get("retention_memory_days"),
        "retention_chat_days": settings.get("retention_chat_days"),
        "memory_expiration_date": settings.get("memory_expiration_date"),
    }


def _why_not_restorable(entry: dict, cfg: AgentConfig | None, is_current: bool, can_restore: bool,
                        policy) -> str | None:
    if is_current:
        return "This is the version in use now."
    if not can_restore:
        return OLD_MEMORY if _is_old(cfg) else "You can view this, but you can't change these settings."
    if entry.get("engine") != cfg.engine:
        return "This version used a different memory system. Memories have to be moved first."
    patch = _patch(cfg, _proposal(entry))
    if not patch:
        return "It uses the same models as the version in use now."
    blockers = _model_blockers({**cfg.to_dict(), **patch}, policy)
    return blockers[0].message if blockers else None


def _by(row: dict, names: dict[str, str] | None) -> dict:
    """Who saved it. Anril's own staff are never identified to a client."""
    if row["actor_role"] == "system_admin":
        return {"id": None, "name": "Anril"}
    return {"id": row["actor_id"],
            "name": (names or {}).get(row["actor_id"]) or _ROLE_NAMES.get(row["actor_role"], "Anril")}


def history(store: AgentConfigStore, actor: Actor, tenant_id: str, companion: dict, *, limit: int = 50,
            names: dict[str, str] | None = None, include_details: bool = False) -> dict:
    agent_id = str(companion["id"])
    cfg = store.get_agent_config(tenant_id, agent_id, actor)
    policy = store.get_policy_internal(tenant_id)
    can_restore = actor.can_edit_agent(tenant_id) and not _is_old(cfg)
    entries = []
    for row in _trail(store, actor, tenant_id, agent_id)[:limit]:
        after = row["after_redacted"]
        is_current = cfg is not None and after.get("config_version") == cfg.config_version
        why = _why_not_restorable(after, cfg, is_current, can_restore, policy)
        entry = {
            "id": str(row["id"]),
            "version": after.get("config_version"),
            "at": row["created_at"],
            "by": _by(row, names),
            "origin": _origin(row),
            "changed": _changes(row["before_redacted"], after),
            "config": {**{f: _named(f, after.get(FIELDS[f])) for f in ("engine", "writer", "reply")},
                       "fallback": [_named("reply", m) for m in after.get("reply_fallback_chain") or ()]},
            "is_current": is_current,
            "restorable": why is None,
            "not_restorable_reason": why,
        }
        if include_details:
            entry["details"] = {f: _named(f, after.get(FIELDS[f])) for f in (
                "weekly_tidy",
                "memory_extraction",
                "memory_categories",
                "retrieval_config",
                "memory_decay",
                "retention_memory_days",
                "retention_chat_days",
                "memory_expiration_date",
            )}
        entries.append(entry)
    return {"character": {"id": agent_id, "name": companion.get("name") or ""}, "can_restore": can_restore,
            "entries": entries}


def _entry_proposal(store: AgentConfigStore, actor: Actor, tenant_id: str, agent_id: str, entry_id: str) -> dict:
    """The models saved in one history entry. The entry must be this character's."""
    for row in _trail(store, actor, tenant_id, agent_id):
        if str(row["id"]) == entry_id:
            return _proposal(row["after_redacted"])
    raise EntryNotFound("That version isn't in this character's history.")


def review_entry(store: AgentConfigStore, actor: Actor, tenant_id: str, companion: dict, entry_id: str, *,
                 business_name: str | None, spend_block: SpendBlock | None = None) -> dict:
    _require_editor(actor, tenant_id)
    proposed = _entry_proposal(store, actor, tenant_id, str(companion["id"]), entry_id)
    out = review(store, actor, tenant_id, companion, proposed, business_name=business_name, spend_block=spend_block)
    out["notes"].append(RESTORE_NOTE)
    return out


def restore(store: AgentConfigStore, actor: Actor, tenant_id: str, companion: dict, entry_id: str, *,
            base_version: int, spend_block: SpendBlock | None = None) -> dict:
    """An earlier entry's models, saved as a NEW version. Memories, chats, billing and history are untouched."""
    _require_editor(actor, tenant_id)
    proposed = _entry_proposal(store, actor, tenant_id, str(companion["id"]), entry_id)
    return apply(store, actor, tenant_id, companion, proposed, base_version=base_version, origin="restore",
                 spend_block=spend_block)
