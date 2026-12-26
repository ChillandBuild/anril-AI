"""Secret-isolated CredentialVault for Release B Gateway.

Resolves credentials strictly by ``(tenant_id, owner_type, provider, route_id)``:
- Enforces BYOK workspace/account isolation (``isolation_verified=True`` required
  for ``customer_byok`` and unique active ``workspace_tag`` per provider/route).
- Masked display only (``...1234``), replacement, revocation, and audit.
- ZERO implicit environment variable or platform key fallback.
- Plaintext keys never appear in exceptions, logs, dicts, SQLite dumps, or repr().
"""

from __future__ import annotations

import logging
import re
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from ..agent_config import (
    Actor,
    AgentConfigStore,
    ConfigError,
    CredentialRef,
    PermissionDeniedError,
)
from ..config_catalog import FundingSourceId, RouteId

logger = logging.getLogger(__name__)

ProviderId = Literal["openrouter", "google", "anthropic"]
_VALID_OWNERS = frozenset({"anril_managed", "customer_byok"})
_VALID_PROVIDERS = frozenset({"openrouter", "google", "anthropic"})
_VALID_ROUTES = frozenset({
    "openrouter",
    "openrouter_standard",
    "google_byok",
    "anthropic_byok",
    "direct_google",
    "direct_anthropic",
})
_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"AIza[A-Za-z0-9_-]{12,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]+", re.IGNORECASE),
    re.compile(r"(?i)((?:x-api-key|x-goog-api-key|authorization)\s*[:=]\s*)[A-Za-z0-9._-]{8,}"),
    re.compile(r"(?i)([?&](?:key|api_key)=)[A-Za-z0-9._-]{8,}"),
)


class CredentialError(RuntimeError):
    """Base error for credential operations. Never carries plaintext secrets."""


class CredentialMissingError(CredentialError):
    """No active credential matched the exact lookup tuple (no fallback used)."""


class CredentialIsolationError(CredentialError):
    """BYOK credential isolation is unverified or conflicts across tenants."""


class CredentialValidationError(CredentialError, ValueError):
    """Invalid credential input metadata or key format."""


def mask_tail(raw_key: str) -> str:
    """Return masked tail (``...1234``) without exposing key prefix or body."""
    cleaned = re.sub(r"\s+", "", raw_key or "")
    if len(cleaned) < 4:
        return "****"
    return f"...{cleaned[-4:]}"


def scrub_secrets(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Replace any known plaintext secret or key pattern in diagnostic text."""
    out = str(text or "")
    for secret in extra_secrets:
        if secret and len(secret) >= 4:
            out = out.replace(secret, "[REDACTED]")
    for pat in _SECRET_PATTERNS:
        if pat.groups >= 1:
            out = pat.sub(r"\1[REDACTED]", out)
        else:
            out = pat.sub("[REDACTED]", out)
    return out


@dataclass(frozen=True)
class NormalizedKey:
    """Validated, non-leaking wrapper around a plaintext provider API key."""

    _value: str = field(repr=False, compare=False)
    masked_tail: str = field(init=False)

    def __post_init__(self) -> None:
        cleaned = _validate_plaintext_key(self._value)
        object.__setattr__(self, "_value", cleaned)
        object.__setattr__(self, "masked_tail", mask_tail(cleaned))

    def expose(self) -> str:
        """Return plaintext exclusively for outbound transport headers."""
        return self._value

    def public_dict(self) -> dict[str, str]:
        return {"masked_tail": self.masked_tail}

    def __repr__(self) -> str:
        return f"NormalizedKey(masked_tail={self.masked_tail!r})"

    def __str__(self) -> str:
        return self.__repr__()


class SecretBackend(Protocol):
    """Server-side secret storage backend holding opaque secret_ref -> plaintext."""

    def put(self, secret_ref: str, plaintext: str) -> None: ...

    def get(self, secret_ref: str) -> str | None: ...

    def delete(self, secret_ref: str) -> None: ...


class InMemorySecretBackend:
    """Thread-safe in-memory secret backend for offline testing and ephemeral vaults."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._items: dict[str, str] = {}

    def put(self, secret_ref: str, plaintext: str) -> None:
        if not secret_ref or not isinstance(secret_ref, str):
            raise CredentialValidationError("Invalid secret_ref")
        if not plaintext or not isinstance(plaintext, str):
            raise CredentialValidationError("Secret value must be a non-empty string")
        with self._lock:
            self._items[secret_ref] = plaintext

    def get(self, secret_ref: str) -> str | None:
        with self._lock:
            return self._items.get(secret_ref)

    def delete(self, secret_ref: str) -> None:
        with self._lock:
            self._items.pop(secret_ref, None)

    def contains_secret(self, plaintext: str) -> bool:
        """Diagnostic helper for tests only."""
        with self._lock:
            return plaintext in self._items.values()

    def __repr__(self) -> str:
        with self._lock:
            return f"InMemorySecretBackend(count={len(self._items)})"


@dataclass(frozen=True)
class ResolvedCredential:
    """Resolved credential handle whose plaintext is hidden from repr/str/dict."""

    ref: CredentialRef
    _secret: str = field(repr=False, compare=False)

    def expose_for_transport(self) -> str:
        """Single explicit accessor used exclusively by provider transports."""
        if not self._secret:
            raise CredentialMissingError(
                f"Credential payload unavailable for route={self.ref.route_id!r}"
            )
        return self._secret

    def public_dict(self) -> dict[str, Any]:
        return self.ref.public_dict()

    def to_dict(self) -> dict[str, Any]:
        return self.public_dict()

    def __repr__(self) -> str:
        return (
            f"ResolvedCredential(id={self.ref.id!r}, tenant_id={self.ref.tenant_id!r}, "
            f"owner_type={self.ref.owner_type!r}, provider={self.ref.provider!r}, "
            f"route_id={self.ref.route_id!r}, masked_tail={self.ref.masked_tail!r}, "
            f"isolation_verified={self.ref.isolation_verified!r})"
        )

    def __str__(self) -> str:
        return self.__repr__()


def _validate_tuple(
    *,
    tenant_id: str,
    owner_type: str,
    provider: str,
    route_id: str,
) -> None:
    if not tenant_id or not isinstance(tenant_id, str):
        raise CredentialValidationError("tenant_id is required")
    if owner_type not in _VALID_OWNERS:
        raise CredentialValidationError(f"Invalid owner_type: {owner_type!r}")
    if provider not in _VALID_PROVIDERS:
        raise CredentialValidationError(f"Invalid provider: {provider!r}")
    if route_id not in _VALID_ROUTES:
        raise CredentialValidationError(f"Invalid route_id: {route_id!r}")


def _validate_plaintext_key(plaintext_key: Any) -> str:
    if not isinstance(plaintext_key, str):
        raise CredentialValidationError("Credential key must be a string")
    stripped = plaintext_key.strip()
    if len(stripped) < 8:
        raise CredentialValidationError("Credential key is too short")
    if any(ch.isspace() for ch in stripped):
        raise CredentialValidationError("Credential key must not contain whitespace")
    return stripped


class CredentialVault:
    """Server-side credential vault backed by AgentConfigStore metadata + SecretBackend."""

    def __init__(
        self,
        *,
        config_store: AgentConfigStore | None = None,
        secret_backend: SecretBackend | None = None,
    ) -> None:
        self._config_store = config_store or AgentConfigStore(":memory:")
        self._secret_backend: SecretBackend = secret_backend or InMemorySecretBackend()
        self._lock = threading.RLock()
        self._audit_events: list[dict[str, Any]] = []
        # Secondary tenant index for cross-tenant BYOK workspace uniqueness checks.
        self._byok_workspaces: dict[tuple[str, str, str], str] = {}
        # Index of active credential id -> secret_ref so rotations clean old secrets.
        self._active_secret_refs: dict[str, str] = {}

    @property
    def config_store(self) -> AgentConfigStore:
        return self._config_store

    def _record_audit(self, action: str, **fields: Any) -> None:
        safe = {}
        for k, v in fields.items():
            if isinstance(v, str):
                safe[k] = scrub_secrets(v)
            else:
                safe[k] = v
        safe["action"] = action
        with self._lock:
            self._audit_events.append(safe)

    def audit_events(self, tenant_id: str, actor: Actor) -> list[dict[str, Any]]:
        if not actor.is_admin():
            raise PermissionDeniedError("Only Anril admins may inspect credential audit events")
        with self._lock:
            return [dict(e) for e in self._audit_events if e.get("tenant_id") == tenant_id]

    def _check_workspace_uniqueness(
        self,
        *,
        tenant_id: str,
        owner_type: str,
        provider: str,
        route_id: str,
        workspace_tag: str | None,
    ) -> None:
        if owner_type != "customer_byok":
            return
        if not workspace_tag or not workspace_tag.strip():
            raise CredentialIsolationError(
                "customer_byok credentials require a non-empty workspace_tag for isolation"
            )
        norm_tag = workspace_tag.strip()
        key = (provider, route_id, norm_tag)
        owner = self._byok_workspaces.get(key)
        if owner is not None and owner != tenant_id:
            raise CredentialIsolationError(
                f"BYOK workspace_tag conflict on provider={provider!r} route={route_id!r}"
            )
        # Durable check across restarts / sibling vault instances sharing the same config store.
        finder = getattr(self._config_store, "find_byok_workspace_owner", None)
        if callable(finder):
            durable_owner = finder(provider=provider, route_id=route_id, workspace_tag=norm_tag)
            if durable_owner is not None and durable_owner != tenant_id:
                raise CredentialIsolationError(
                    f"BYOK workspace_tag conflict on provider={provider!r} route={route_id!r}"
                )

    def store_credential(
        self,
        *,
        tenant_id: str,
        owner_type: FundingSourceId,
        provider: ProviderId,
        route_id: RouteId,
        plaintext_key: str,
        actor: Actor,
        workspace_tag: str | None = None,
        isolation_verified: bool = False,
        cred_id: str | None = None,
    ) -> CredentialRef:
        if not actor.is_admin():
            raise PermissionDeniedError("Only Anril admins may store credentials")
        _validate_tuple(
            tenant_id=tenant_id,
            owner_type=owner_type,
            provider=provider,
            route_id=route_id,
        )
        clean_key = _validate_plaintext_key(plaintext_key)
        norm_tag = workspace_tag.strip() if isinstance(workspace_tag, str) and workspace_tag.strip() else None

        with self._lock:
            if owner_type == "customer_byok" and isolation_verified:
                self._check_workspace_uniqueness(
                    tenant_id=tenant_id,
                    owner_type=owner_type,
                    provider=provider,
                    route_id=route_id,
                    workspace_tag=norm_tag,
                )

            existing_refs = [
                c
                for c in self._config_store.list_credential_refs_internal(tenant_id)
                if c.owner_type == owner_type and c.provider == provider and c.route_id == route_id
            ]
            old_secret_refs = [c.secret_ref for c in existing_refs]

            new_id = cred_id or f"cred-{uuid.uuid4().hex[:12]}"
            secret_ref = f"vault://{tenant_id}/{provider}/{route_id}/{uuid.uuid4().hex}"
            ref = CredentialRef(
                id=new_id,
                tenant_id=tenant_id,
                owner_type=owner_type,
                provider=provider,
                route_id=route_id,
                secret_ref=secret_ref,
                masked_tail=mask_tail(clean_key),
                workspace_tag=norm_tag,
                isolation_verified=bool(isolation_verified) if owner_type == "customer_byok" else True,
                status="active",
                created_by=actor.user_id,
            )

            self._secret_backend.put(secret_ref, clean_key)
            try:
                saved = self._config_store.register_credential_ref(ref, actor)
            except BaseException:
                self._secret_backend.delete(secret_ref)
                raise

            # Retire old secret material immediately.
            for old_ref in old_secret_refs:
                if old_ref != secret_ref:
                    self._secret_backend.delete(old_ref)
            self._active_secret_refs[saved.id] = saved.secret_ref
            if owner_type == "customer_byok" and saved.isolation_verified and saved.workspace_tag:
                self._byok_workspaces[(provider, route_id, saved.workspace_tag)] = tenant_id

            self._record_audit(
                "credential.stored",
                tenant_id=tenant_id,
                actor_id=actor.user_id,
                cred_id=saved.id,
                owner_type=owner_type,
                provider=provider,
                route_id=route_id,
                masked_tail=saved.masked_tail,
                workspace_tag=saved.workspace_tag,
                isolation_verified=saved.isolation_verified,
            )
            return saved

    def replace_credential(
        self,
        *,
        tenant_id: str,
        cred_id: str,
        new_plaintext_key: str,
        actor: Actor,
        workspace_tag: str | None = None,
        isolation_verified: bool = False,
    ) -> CredentialRef:
        if not actor.is_admin():
            raise PermissionDeniedError("Only Anril admins may replace credentials")
        clean_key = _validate_plaintext_key(new_plaintext_key)
        with self._lock:
            existing = next(
                (c for c in self._config_store.list_credential_refs_internal(tenant_id) if c.id == cred_id),
                None,
            )
            if existing is None:
                raise CredentialMissingError(f"Credential {cred_id!r} not found for tenant")
            old_tail = existing.masked_tail
            old_secret_ref = existing.secret_ref
            new_tag = (
                workspace_tag.strip()
                if isinstance(workspace_tag, str) and workspace_tag.strip()
                else existing.workspace_tag
            )
            saved = self.store_credential(
                tenant_id=tenant_id,
                owner_type=existing.owner_type,
                provider=existing.provider,
                route_id=existing.route_id,
                plaintext_key=clean_key,
                actor=actor,
                workspace_tag=new_tag,
                isolation_verified=isolation_verified,
                cred_id=existing.id,
            )
            if old_secret_ref != saved.secret_ref:
                self._secret_backend.delete(old_secret_ref)
            if (
                existing.owner_type == "customer_byok"
                and existing.workspace_tag
                and (not saved.isolation_verified or existing.workspace_tag != saved.workspace_tag)
            ):
                ws_key = (existing.provider, existing.route_id, existing.workspace_tag)
                if self._byok_workspaces.get(ws_key) == tenant_id:
                    self._byok_workspaces.pop(ws_key, None)
            self._record_audit(
                "credential.replaced",
                tenant_id=tenant_id,
                actor_id=actor.user_id,
                cred_id=saved.id,
                owner_type=saved.owner_type,
                provider=saved.provider,
                route_id=saved.route_id,
                old_masked_tail=old_tail,
                new_masked_tail=saved.masked_tail,
                isolation_verified=saved.isolation_verified,
            )
            return saved

    def verify_isolation(
        self,
        *,
        tenant_id: str,
        cred_id: str,
        workspace_tag: str,
        actor: Actor,
    ) -> CredentialRef:
        if not actor.is_admin():
            raise PermissionDeniedError("Only Anril admins may verify BYOK isolation")
        norm_tag = (workspace_tag or "").strip()
        if not norm_tag:
            raise CredentialIsolationError("workspace_tag is required to verify BYOK isolation")
        with self._lock:
            existing = next(
                (c for c in self._config_store.list_credential_refs_internal(tenant_id) if c.id == cred_id),
                None,
            )
            if existing is None:
                raise CredentialMissingError(f"Credential {cred_id!r} not found for tenant")
            if existing.status != "active" or existing.revoked_at:
                raise ConfigError("Cannot verify isolation on a revoked or inactive credential")
            self._check_workspace_uniqueness(
                tenant_id=tenant_id,
                owner_type=existing.owner_type,
                provider=existing.provider,
                route_id=existing.route_id,
                workspace_tag=norm_tag,
            )
            updated = CredentialRef(
                id=existing.id,
                tenant_id=existing.tenant_id,
                owner_type=existing.owner_type,
                provider=existing.provider,
                route_id=existing.route_id,
                secret_ref=existing.secret_ref,
                masked_tail=existing.masked_tail,
                workspace_tag=norm_tag,
                isolation_verified=True,
                status=existing.status,
                created_by=existing.created_by,
                created_at=existing.created_at,
                revoked_at=existing.revoked_at,
            )
            saved = self._config_store.register_credential_ref(updated, actor)
            if saved.owner_type == "customer_byok":
                self._byok_workspaces[(saved.provider, saved.route_id, norm_tag)] = tenant_id
            self._record_audit(
                "credential.isolation_verified",
                tenant_id=tenant_id,
                actor_id=actor.user_id,
                cred_id=saved.id,
                provider=saved.provider,
                route_id=saved.route_id,
                masked_tail=saved.masked_tail,
                workspace_tag=norm_tag,
            )
            return saved

    def revoke_credential(self, *, tenant_id: str, cred_id: str, actor: Actor) -> CredentialRef:
        if not actor.is_admin():
            raise PermissionDeniedError("Only Anril admins may revoke credentials")
        with self._lock:
            existing = next(
                (c for c in self._config_store.list_credential_refs_internal(tenant_id) if c.id == cred_id),
                None,
            )
            if existing is None:
                raise CredentialMissingError(f"Credential {cred_id!r} not found for tenant")
            revoked = self._config_store.revoke_credential_ref(tenant_id, cred_id, actor)
            self._secret_backend.delete(existing.secret_ref)
            self._active_secret_refs.pop(cred_id, None)
            if existing.owner_type == "customer_byok" and existing.workspace_tag:
                ws_key = (existing.provider, existing.route_id, existing.workspace_tag)
                if self._byok_workspaces.get(ws_key) == tenant_id:
                    self._byok_workspaces.pop(ws_key, None)
            self._record_audit(
                "credential.revoked",
                tenant_id=tenant_id,
                actor_id=actor.user_id,
                cred_id=revoked.id,
                owner_type=revoked.owner_type,
                provider=revoked.provider,
                route_id=revoked.route_id,
                masked_tail=revoked.masked_tail,
            )
            return revoked

    def list_masked(self, tenant_id: str, actor: Actor) -> list[dict[str, Any]]:
        """Admin-only masked credential inventory (never includes secret_ref or plaintext)."""
        refs = self._config_store.list_credential_refs(tenant_id, actor)
        return [r.public_dict() for r in refs]

    def resolve(
        self,
        *,
        tenant_id: str,
        owner_type: FundingSourceId,
        provider: ProviderId,
        route_id: RouteId,
        expected_workspace_tag: str | None = None,
    ) -> ResolvedCredential:
        """Resolve exact ``(tenant_id, owner_type, provider, route_id)`` credential.

        NEVER falls back to environment variables, platform keys, another owner_type,
        or another tenant.
        """
        _validate_tuple(
            tenant_id=tenant_id,
            owner_type=owner_type,
            provider=provider,
            route_id=route_id,
        )
        with self._lock:
            refs = self._config_store.list_credential_refs_internal(tenant_id)
            match = next(
                (
                    c
                    for c in refs
                    if c.tenant_id == tenant_id
                    and c.owner_type == owner_type
                    and c.provider == provider
                    and c.route_id == route_id
                    and c.status == "active"
                    and not c.revoked_at
                ),
                None,
            )
            if match is None:
                self._record_audit(
                    "credential.resolve_missing",
                    tenant_id=tenant_id,
                    owner_type=owner_type,
                    provider=provider,
                    route_id=route_id,
                )
                raise CredentialMissingError(
                    f"No active credential for tenant={tenant_id!r} owner_type={owner_type!r} "
                    f"provider={provider!r} route={route_id!r}"
                )

            if match.owner_type == "customer_byok":
                if not match.isolation_verified:
                    self._record_audit(
                        "credential.resolve_isolation_blocked",
                        tenant_id=tenant_id,
                        cred_id=match.id,
                        owner_type=owner_type,
                        provider=provider,
                        route_id=route_id,
                        reason="isolation_unverified",
                    )
                    raise CredentialIsolationError(
                        f"BYOK isolation unverified for route={route_id!r} cred_id={match.id!r}"
                    )
                if not match.workspace_tag or not match.workspace_tag.strip():
                    raise CredentialIsolationError(
                        f"BYOK workspace_tag missing for route={route_id!r} cred_id={match.id!r}"
                    )
                self._check_workspace_uniqueness(
                    tenant_id=tenant_id,
                    owner_type=match.owner_type,
                    provider=match.provider,
                    route_id=match.route_id,
                    workspace_tag=match.workspace_tag,
                )
                if expected_workspace_tag is not None and match.workspace_tag != expected_workspace_tag.strip():
                    raise CredentialIsolationError(
                        f"BYOK workspace_tag mismatch for route={route_id!r}"
                    )

            secret = self._secret_backend.get(match.secret_ref)
            if not secret:
                self._record_audit(
                    "credential.resolve_missing_secret",
                    tenant_id=tenant_id,
                    cred_id=match.id,
                    owner_type=owner_type,
                    provider=provider,
                    route_id=route_id,
                )
                raise CredentialMissingError(
                    f"Vault secret missing for cred_id={match.id!r} route={route_id!r}"
                )

            self._record_audit(
                "credential.resolved",
                tenant_id=tenant_id,
                cred_id=match.id,
                owner_type=owner_type,
                provider=provider,
                route_id=route_id,
                masked_tail=match.masked_tail,
            )
            return ResolvedCredential(ref=match, _secret=secret)

    def __repr__(self) -> str:
        return f"CredentialVault(backend={type(self._secret_backend).__name__})"
