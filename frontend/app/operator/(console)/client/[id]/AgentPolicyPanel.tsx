"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  KeyRound,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import {
  FIXED_EMBEDDING_DEFAULT_ROUTE,
  FIXED_EMBEDDING_DIMS,
  FIXED_EMBEDDING_MODEL,
  ROLLOUT_COPY,
  containsPlaintextSecret,
  maskSecretValue,
  operatorAgentPolicyApi,
  parseConflictError,
  picoToUsdString,
  usdStringToPico,
  type CatalogPayload,
  type ClientPolicy,
  type CredentialRefPublic,
  type FundingSourceId,
  type NewAgentEngineId,
  buildClientPolicyUpdate,
  newAgentEngines,
  newAgentPresets,
  withoutRetiredEngines,
  type PresetId,
  type RouteId,
  type StuckMemoryResponse,
} from "@/lib/agentConfigApi";
import { OperatorToggle } from "../../components/operator-toggle";
import { Select } from "@/components/ui/Select";
import { SkeletonCard } from "./components/skeleton";
import { POLICY_PERMISSIONS, PolicyModelsTable, emptyAllowedNote } from "./PolicyModelsTable";

const CARD_CLS = "rounded-card border border-border bg-white p-5 shadow-sm";
const INPUT_CLS =
  "w-full rounded-xl border border-border bg-white px-3 py-2 text-sm text-ink outline-none transition-colors focus:border-primary disabled:opacity-60";
const BTN_PRIMARY =
  "inline-flex items-center justify-center gap-1.5 rounded-xl bg-primary px-4 py-2 text-sm font-semibold text-white transition-colors hover:bg-primary-dark disabled:cursor-not-allowed disabled:opacity-50";
const BTN_SECONDARY =
  "inline-flex items-center justify-center gap-1.5 rounded-xl border border-border bg-white px-3.5 py-2 text-xs font-semibold text-ink transition-colors hover:bg-surface-mid disabled:cursor-not-allowed disabled:opacity-50";
const BTN_DANGER_SM =
  "inline-flex items-center justify-center gap-1 rounded-lg border border-danger/30 bg-white px-2.5 py-1 text-xs font-medium text-danger hover:bg-danger/5 disabled:opacity-50";

export function defaultPolicyDraft(tenantId: string): ClientPolicy {
  return {
    tenant_id: tenantId,
    policy_version: 0,
    allowed_reply_models: [],
    allowed_writer_models: [],
    allowed_engines: [],
    allowed_presets: [],
    allow_advanced_timing: false,
    allow_specialised_writers: false,
    allow_small_talk: false,
    allow_fallbacks: false,
    allow_sharing: false,
    allow_retention_edit: false,
    allow_unverified_models: false,
    release_b_rollout_enabled: false,
    settings_enabled: false,
    runtime_enabled: false,
    provider_routes: {
      google: "google_byok",
      anthropic: "anthropic_byok",
      embedding: FIXED_EMBEDDING_DEFAULT_ROUTE,
    },
    default_funding_source: "anril_managed",
    credit_fallback_enabled: false,
    credit_fallback_sources: [],
    daily_limit_usd_pico: null,
    monthly_limit_usd_pico: null,
    emergency_allowance_usd_pico: 0,
    budget_timezone: "UTC",
    alert_thresholds_pct: [80, 95, 100],
    alert_channels: [],
    max_retention_memory_days: null,
    max_retention_chat_days: null,
  };
}

function toggleListItem<T>(list: T[], item: T): T[] {
  return list.includes(item) ? list.filter((x) => x !== item) : [...list, item];
}

function parseIntList(text: string): number[] {
  return text
    .split(",")
    .map((s) => Number(s.trim()))
    .filter((n) => Number.isFinite(n) && n > 0 && n <= 100);
}

function parseStringList(text: string): string[] {
  return text
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

function routeOptionsForProvider(provider: "openrouter" | "google" | "anthropic"): { value: RouteId; label: string }[] {
  if (provider === "google") {
    return [{ value: "direct_google", label: "Direct Google API" }];
  }
  if (provider === "anthropic") {
    return [{ value: "direct_anthropic", label: "Direct Anthropic API" }];
  }
  return [
    { value: "openrouter", label: "OpenRouter" },
    { value: "openrouter_standard", label: "OpenRouter Standard (Luna)" },
    { value: "google_byok", label: "Google BYOK (via OpenRouter)" },
    { value: "anthropic_byok", label: "Anthropic BYOK (via OpenRouter)" },
  ];
}

/**
 * Operator Console admin-only AI & Memory Policy panel.
 *
 * Intentionally excludes Release C commercial billing (no subscriptions, wallets,
 * invoices, markups, top-ups, or profit views). Never displays or logs raw secrets.
 */
export function AgentPolicyPanel({ tenantId }: { tenantId: string }) {
  const [catalog, setCatalog] = useState<CatalogPayload | null>(null);
  const [savedPolicy, setSavedPolicy] = useState<ClientPolicy | null>(null);
  const [draft, setDraft] = useState<ClientPolicy | null>(null);
  const [creds, setCreds] = useState<CredentialRefPublic[]>([]);
  const [credsError, setCredsError] = useState<string | null>(null);
  const [stuck, setStuck] = useState<StuckMemoryResponse | null>(null);
  const [stuckNote, setStuckNote] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [conflictMsg, setConflictMsg] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  // Spend text inputs (USD strings converted to picodollars on save)
  const [dailyUsd, setDailyUsd] = useState("");
  const [monthlyUsd, setMonthlyUsd] = useState("");
  const [emergencyUsd, setEmergencyUsd] = useState("0");
  const [thresholdsText, setThresholdsText] = useState("80, 95, 100");
  const [channelsText, setChannelsText] = useState("");

  // Add vault credential reference form (NEVER accepts or displays raw API keys)
  const [credProvider, setCredProvider] = useState<"openrouter" | "google" | "anthropic">("openrouter");
  const [credRoute, setCredRoute] = useState<RouteId>("openrouter");
  const [credSecretRef, setCredSecretRef] = useState("");
  const [credTailHint, setCredTailHint] = useState("");
  const [credWorkspaceTag, setCredWorkspaceTag] = useState("");
  const [credIsolationVerified, setCredIsolationVerified] = useState(false);
  const [credError, setCredError] = useState<string | null>(null);
  const [credSaving, setCredSaving] = useState(false);
  const [revokingId, setRevokingId] = useState<string | null>(null);
  const [recoveringKey, setRecoveringKey] = useState<string | null>(null);

  const syncSpendInputs = useCallback((p: ClientPolicy) => {
    setDailyUsd(picoToUsdString(p.daily_limit_usd_pico));
    setMonthlyUsd(picoToUsdString(p.monthly_limit_usd_pico));
    setEmergencyUsd(picoToUsdString(p.emergency_allowance_usd_pico) || "0");
    setThresholdsText(p.alert_thresholds_pct.join(", "));
    setChannelsText(p.alert_channels.join(", "));
  }, []);

  const loadStuck = useCallback(async () => {
    setStuckNote(null);
    try {
      const res = await operatorAgentPolicyApi.getStuckMemory(tenantId);
      setStuck(res);
    } catch (e) {
      const status = (e as { status?: number }).status;
      setStuck(null);
      setStuckNote(
        status === 409
          ? "Mem0 runtime is not active on this server. No unresolved holds to display."
          : e instanceof Error
            ? e.message
            : "Could not load stuck holds.",
      );
    }
  }, [tenantId]);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    setCredsError(null);
    setConflictMsg(null);
    try {
      const [catRes, polRes, credsRes] = await Promise.allSettled([
        operatorAgentPolicyApi.getCatalog(),
        operatorAgentPolicyApi.getPolicy(tenantId),
        operatorAgentPolicyApi.listCredentialRefs(tenantId),
      ]);

      const errors: string[] = [];
      let loadedCatalog: CatalogPayload | null = null;
      if (catRes.status === "fulfilled") {
        loadedCatalog = catRes.value;
        setCatalog(catRes.value);
      } else {
        setCatalog(null);
        errors.push(
          catRes.reason instanceof Error && catRes.reason.message
            ? `Catalogue: ${catRes.reason.message}`
            : "Could not load authorised AI model catalogue.",
        );
      }

      if (polRes.status === "fulfilled") {
        if (polRes.value.configured === false) {
          // Backend returns policy_version=1 placeholder when no row exists yet; first PUT expects 0.
          setSavedPolicy(null);
          const initialDraft = { ...withoutRetiredEngines(polRes.value), policy_version: 0 };
          setDraft(initialDraft);
          syncSpendInputs(initialDraft);
        } else {
          setSavedPolicy(polRes.value);
          setDraft(withoutRetiredEngines(polRes.value));
          syncSpendInputs(polRes.value);
        }
      } else {
        const status = (polRes.reason as { status?: number })?.status;
        if (status === 404 && loadedCatalog) {
          const initial = defaultPolicyDraft(tenantId);
          setSavedPolicy(null);
          setDraft(initial);
          syncSpendInputs(initial);
        } else {
          setSavedPolicy(null);
          setDraft(null);
          errors.push(
            polRes.reason instanceof Error && polRes.reason.message
              ? `Policy: ${polRes.reason.message}`
              : "Could not load AI policy.",
          );
        }
      }

      if (credsRes.status === "fulfilled") {
        setCreds(credsRes.value);
      } else {
        setCreds([]);
        setCredsError(
          credsRes.reason instanceof Error && credsRes.reason.message
            ? credsRes.reason.message
            : "Could not load credential references.",
        );
      }

      if (errors.length > 0) {
        setLoadError(errors.join(" · "));
      }
      await loadStuck();
    } finally {
      setLoading(false);
    }
  }, [tenantId, syncSpendInputs, loadStuck]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const replyCatalog = useMemo(() => (catalog ? catalog.models.filter((m) => m.can_reply) : []), [catalog]);
  const writerCatalog = useMemo(() => (catalog ? catalog.models.filter((m) => m.can_write) : []), [catalog]);
  const engineChoices = useMemo(() => (catalog ? newAgentEngines(catalog) : []), [catalog]);
  const presetChoices = useMemo(() => (catalog ? newAgentPresets(catalog) : []), [catalog]);

  const savePolicy = async () => {
    if (!draft) return;
    setSaving(true);
    setConflictMsg(null);
    try {
      const expectedVersion = savedPolicy?.policy_version ?? 0;
      const saved = await operatorAgentPolicyApi.putPolicy(tenantId, buildClientPolicyUpdate(draft, {
        expectedVersion,
        dailyLimitUsdPico: usdStringToPico(dailyUsd),
        monthlyLimitUsdPico: usdStringToPico(monthlyUsd),
        emergencyAllowanceUsdPico: usdStringToPico(emergencyUsd) ?? 0,
        alertThresholdsPct: parseIntList(thresholdsText),
        alertChannels: parseStringList(channelsText),
      }));
      setSavedPolicy(saved);
      setDraft(saved);
      syncSpendInputs(saved);
      toast.success(`AI & Memory Policy saved (v${saved.policy_version}).`);
    } catch (err) {
      const conflict = parseConflictError(err, "AI & Memory Policy");
      if (conflict) {
        setConflictMsg(conflict.message);
      } else {
        toast.error(err instanceof Error ? err.message : "Failed to save AI policy.");
      }
    } finally {
      setSaving(false);
    }
  };

  const handleAddCredential = async (e: React.FormEvent) => {
    e.preventDefault();
    setCredError(null);
    const trimmedRef = credSecretRef.trim();
    const trimmedTag = credWorkspaceTag.trim();
    if (!trimmedRef) {
      setCredError("Enter a vault pointer (for example vault://tenant/openrouter).");
      return;
    }
    if (containsPlaintextSecret(trimmedRef)) {
      setCredSecretRef("");
      setCredError("Raw API keys are rejected and cleared immediately. Store the key in your server vault and enter only its vault reference.");
      return;
    }
    if (trimmedTag && containsPlaintextSecret(trimmedTag)) {
      setCredWorkspaceTag("");
      setCredError("Raw API keys are rejected in workspace_tag and cleared immediately. Enter a plain label such as prod-default.");
      return;
    }
    if (credTailHint.trim().length < 4 && credTailHint.trim().length > 0) {
      setCredError("Enter the last 4 characters for identification (masked automatically).");
      return;
    }
    setCredSaving(true);
    try {
      const created = await operatorAgentPolicyApi.addCredentialRef(tenantId, {
        owner_type: "anril_managed",
        provider: credProvider,
        route_id: credRoute,
        secret_ref: trimmedRef,
        masked_tail: maskSecretValue(credTailHint),
        workspace_tag: trimmedTag || null,
        isolation_verified: credIsolationVerified,
      });
      setCreds((prev) => [...prev.filter((c) => c.id !== created.id), created]);
      setCredSecretRef("");
      setCredTailHint("");
      setCredWorkspaceTag("");
      setCredIsolationVerified(false);
      toast.success("Vault credential reference added (masked).");
    } catch (err) {
      setCredError(err instanceof Error ? err.message : "Could not add credential reference.");
    } finally {
      setCredSaving(false);
    }
  };

  const handleRevokeCredential = async (credId: string) => {
    setRevokingId(credId);
    try {
      const updated = await operatorAgentPolicyApi.deleteCredentialRef(tenantId, credId);
      setCreds((prev) => prev.map((c) => (c.id === credId ? updated : c)));
      toast.success("Credential reference revoked.");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not revoke credential reference.");
    } finally {
      setRevokingId(null);
    }
  };

  const handleAcceptCharge = async (chargeId: number) => {
    setRecoveringKey(`charge:${chargeId}`);
    try {
      await operatorAgentPolicyApi.acceptMemoryCharge(tenantId, chargeId);
      toast.success(`Unresolved charge #${chargeId} accepted.`);
      await loadStuck();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not accept charge.");
    } finally {
      setRecoveringKey(null);
    }
  };

  const handleRetryTurn = async (seq: number) => {
    setRecoveringKey(`turn:${seq}`);
    try {
      await operatorAgentPolicyApi.retryMemoryTurn(tenantId, seq);
      toast.success(`Parked turn #${seq} queued for retry.`);
      await loadStuck();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not retry parked turn.");
    } finally {
      setRecoveringKey(null);
    }
  };

  if (loading) {
    return (
      <div className="space-y-4">
        <SkeletonCard />
        <SkeletonCard />
      </div>
    );
  }

  if (!catalog || !draft) {
    return (
      <div role="alert" className={`${CARD_CLS} space-y-3 border-danger/25 bg-danger/5`}>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex items-start gap-2.5">
            <AlertTriangle size={17} className="mt-0.5 shrink-0 text-danger" aria-hidden="true" />
            <div>
              <h2 className="text-sm font-semibold text-danger">
                Could not load AI &amp; Memory Policy
              </h2>
              <p className="mt-0.5 text-xs text-ink">
                {loadError || "Live catalogue or policy data is unavailable — policy editing is paused."}
              </p>
              <p className="mt-1 text-xs text-ink-secondary">
                No fixture or placeholder catalogue data is displayed. Retry when the operator API is reachable.
              </p>
            </div>
          </div>
          <button type="button" onClick={loadAll} className={BTN_SECONDARY}>
            <RefreshCw size={13} aria-hidden="true" />
            Retry
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Header & save bar */}
      <div className={`${CARD_CLS} flex flex-wrap items-center justify-between gap-4`}>
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <ShieldCheck size={17} className="text-primary" aria-hidden="true" />
            <h2 className="text-sm font-semibold text-ink">Admin AI &amp; Memory Policy</h2>
            <span className="rounded-full bg-surface-mid px-2 py-0.5 font-mono text-[11px] text-ink-secondary">
              {savedPolicy ? `v${savedPolicy.policy_version}` : "Unsaved (v0)"}
            </span>
          </div>
          <p className="mt-1 text-xs text-ink-muted">
            Authorised models, engines, provider routes, masked credential references, and safety limits for this client.
            Changes do not rewrite already-saved agent configs.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button type="button" onClick={loadAll} className={BTN_SECONDARY}>
            <RefreshCw size={13} aria-hidden="true" />
            Reload
          </button>
          <button type="button" onClick={savePolicy} disabled={saving} className={BTN_PRIMARY}>
            {saving ? (
              <>
                <Loader2 size={14} className="animate-spin" aria-hidden="true" />
                Saving…
              </>
            ) : (
              "Save policy"
            )}
          </button>
        </div>
      </div>

      {/* 409 Optimistic concurrency conflict banner */}
      {conflictMsg && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900"
        >
          <div className="flex items-start gap-2">
            <AlertTriangle size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
            <div>
              <p className="font-semibold">Policy conflict (HTTP 409)</p>
              <p className="text-xs">{conflictMsg}</p>
            </div>
          </div>
          <button type="button" onClick={loadAll} className={BTN_SECONDARY}>
            <RefreshCw size={13} aria-hidden="true" />
            Reload latest
          </button>
        </div>
      )}

      {loadError && (
        <div role="alert" className="rounded-xl border border-danger/25 bg-danger/5 px-4 py-3 text-xs text-danger">
          {loadError}
        </div>
      )}

      {/* Allowed Reply & Writer Models (Full catalogue inventory: 14 reply / 13 writer) */}
      <section className={`${CARD_CLS} space-y-5`}>
        <div>
          <h3 className="text-sm font-semibold text-ink">Allowed Models Catalogue</h3>
          <p className="mt-0.5 text-xs text-ink-muted">
            {replyCatalog.length} reply models · {writerCatalog.length} writer models. Blocked models can never be picked.
          </p>
        </div>

        {[emptyAllowedNote(draft.allowed_reply_models, "reply model"), emptyAllowedNote(draft.allowed_writer_models, "memory writer")].map(
          (note) =>
            note && (
              <p key={note} role="status" className="text-xs text-danger">
                {note}
              </p>
            ),
        )}
        <PolicyModelsTable
          models={catalog.models}
          allowedReply={draft.allowed_reply_models}
          allowedWriter={draft.allowed_writer_models}
          onToggle={(role, modelId) =>
            setDraft((p) => {
              if (!p) return p;
              const key = role === "reply" ? "allowed_reply_models" : "allowed_writer_models";
              return { ...p, [key]: toggleListItem(p[key], modelId) };
            })
          }
        />
      </section>

      {/* Allowed Engines & Presets */}
      <div className="grid gap-6 lg:grid-cols-2">
        <section className={`${CARD_CLS} space-y-3`}>
          <div>
            <h3 className="text-sm font-semibold text-ink">Allowed Memory Engines</h3>
            <p className="text-xs text-ink-muted">
              The business picks the engine for each agent. Embedding is fixed to{" "}
              <span className="font-mono">{FIXED_EMBEDDING_MODEL} ({FIXED_EMBEDDING_DIMS}d)</span>.
            </p>
          </div>
          {emptyAllowedNote(draft.allowed_engines, "memory engine") && (
            <p role="status" className="text-xs text-danger">
              {emptyAllowedNote(draft.allowed_engines, "memory engine")}
            </p>
          )}
          <div className="space-y-2">
            {engineChoices.map((eng) => {
              const id = eng.id as NewAgentEngineId;
              return (
                <label
                  key={eng.id}
                  className="flex cursor-pointer items-center justify-between rounded-xl border border-border-subtle px-3 py-2.5 text-sm hover:bg-surface-mid/40"
                >
                  <span>
                    <span className="font-medium text-ink">{eng.label.replace("Mem0 OSS", "Mem0")}</span>
                  </span>
                  <input
                    type="checkbox"
                    checked={draft.allowed_engines.includes(id)}
                    onChange={() =>
                      setDraft((p) => (p ? {
                        ...p,
                        allowed_engines: toggleListItem(p.allowed_engines, id),
                      } : p))
                    }
                    className="h-4 w-4 accent-primary"
                  />
                </label>
              );
            })}
          </div>
        </section>

        <section className={`${CARD_CLS} space-y-3`}>
          <div>
            <h3 className="text-sm font-semibold text-ink">Allowed Presets ({presetChoices.length})</h3>
            <p className="text-xs text-ink-muted">
              Authorised preset choices shown to this client when configuring agents.
            </p>
          </div>
          <div className="grid grid-cols-2 gap-2">
            {presetChoices.map((preset) => (
              <label
                key={preset.id}
                className="flex cursor-pointer items-center justify-between gap-2 rounded-xl border border-border-subtle px-3 py-2 text-xs hover:bg-surface-mid/40"
              >
                <span className="min-w-0">
                  <span className="block truncate font-semibold text-ink">{preset.label}</span>
                  <span className="block truncate text-[10px] text-ink-muted">
                    {preset.engine
                      ? (engineChoices.find((e) => e.id === preset.engine)?.label ?? preset.engine).replace("Mem0 OSS", "Mem0")
                      : "The business picks"}
                  </span>
                </span>
                <input
                  type="checkbox"
                  checked={draft.allowed_presets.includes(preset.id as PresetId)}
                  onChange={() =>
                    setDraft((p) => (p ? {
                      ...p,
                      allowed_presets: toggleListItem(p.allowed_presets, preset.id as PresetId),
                    } : p))
                  }
                  className="h-4 w-4 shrink-0 accent-primary"
                />
              </label>
            ))}
          </div>
        </section>
      </div>

      <section className={`${CARD_CLS} space-y-4`}>
        <h3 className="text-sm font-semibold text-ink">AI &amp; Memory access</h3>
        {([
          { key: "settings_enabled", label: "Customer settings", helper: "Allow this client to view and edit AI and memory settings." },
          { key: "runtime_enabled", label: "AI and memory runtime", helper: "Allow this client’s configured agents to use the new AI and memory runtime. New-agent rollout is controlled separately." },
        ] as const).map(({ key, label, helper }) => (
          <div key={key} className="flex items-start justify-between gap-3 rounded-xl border border-border-subtle p-3">
            <div><p className="text-xs font-semibold text-ink">{label}</p><p className="text-[11px] text-ink-muted">{helper}</p></div>
            <OperatorToggle checked={draft[key] ?? false} onChange={(next) => setDraft((p) => p ? { ...p, [key]: next } : p)} size="sm" aria-label={label} />
          </div>
        ))}
      </section>

      {/* Memory rollout */}
      <section className={`${CARD_CLS} space-y-4`}>
        <h3 className="text-sm font-semibold text-ink">Memory Rollout</h3>
        <div className="flex items-start justify-between gap-3 rounded-xl border border-border-subtle p-3">
          <div>
            <p className="text-xs font-semibold text-ink">{ROLLOUT_COPY.label}</p>
            <p className="text-[11px] text-ink-muted">{ROLLOUT_COPY.helper}</p>
          </div>
          <OperatorToggle
            checked={draft.release_b_rollout_enabled ?? false}
            onChange={(next) => setDraft((p) => (p ? { ...p, release_b_rollout_enabled: next } : p))}
            size="sm"
            aria-label={ROLLOUT_COPY.label}
          />
        </div>
      </section>

      {/* Advanced Feature Permissions */}
      <section className={`${CARD_CLS} space-y-4`}>
        <div>
          <h3 className="text-sm font-semibold text-ink">Advanced Customer Permissions</h3>
          <p className="text-xs text-ink-muted">
            Controls which advanced settings this client can edit on their own agents.
          </p>
        </div>
        <div className="grid gap-3 md:grid-cols-2">
          {POLICY_PERMISSIONS.map(([key, title, desc]) => (
            <div key={key} className="flex items-start justify-between gap-3 rounded-xl border border-border-subtle p-3">
              <div>
                <p className="text-xs font-semibold text-ink">{title}</p>
                <p className="text-[11px] text-ink-muted">{desc}</p>
              </div>
              <OperatorToggle
                checked={draft[key]}
                onChange={(next) => setDraft((p) => (p ? { ...p, [key]: next } : p))}
                size="sm"
                aria-label={title}
              />
            </div>
          ))}
        </div>

        <div className="grid gap-4 border-t border-border-subtle pt-4 sm:grid-cols-2">
          <div className="space-y-1">
            <label htmlFor="max-retention-memory" className="text-xs font-medium text-ink">
              Max memory retention (days)
            </label>
            <input
              id="max-retention-memory"
              type="number"
              min={1}
              value={draft.max_retention_memory_days ?? ""}
              onChange={(e) =>
                setDraft((p) => (p ? {
                  ...p,
                  max_retention_memory_days: e.target.value ? Number(e.target.value) : null,
                } : p))
              }
              placeholder="No ceiling"
              className={INPUT_CLS}
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="max-retention-chat" className="text-xs font-medium text-ink">
              Max chat retention (days)
            </label>
            <input
              id="max-retention-chat"
              type="number"
              min={1}
              value={draft.max_retention_chat_days ?? ""}
              onChange={(e) =>
                setDraft((p) => (p ? {
                  ...p,
                  max_retention_chat_days: e.target.value ? Number(e.target.value) : null,
                } : p))
              }
              placeholder="No ceiling"
              className={INPUT_CLS}
            />
          </div>
        </div>
      </section>

      {/* Funding Source, Provider Routes & Credit Fallback */}
      <section className={`${CARD_CLS} space-y-5`}>
        <div>
          <h3 className="text-sm font-semibold text-ink">Funding Source &amp; Provider Routes</h3>
          <p className="text-xs text-ink-muted">
            Embeddings use the Gemini API directly by default. Google and Anthropic chat models default to OpenRouter BYOK. Credit fallback is off by default.
          </p>
        </div>

        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
          <div className="space-y-1.5">
            <label htmlFor="default-funding-source" className="block text-xs font-medium text-ink">
              Default funding source
            </label>
            <Select
              id="default-funding-source"
              value={draft.default_funding_source}
              onChange={(v) => setDraft((p) => (p ? { ...p, default_funding_source: v as FundingSourceId } : p))}
              options={[
                { value: "anril_managed", label: "Anril Managed (default)" },
                ...(draft.default_funding_source === "customer_byok" ? [{ value: "customer_byok", label: "Existing customer key", disabled: true }] : []),
              ]}
            />
          </div>

          <div className="space-y-1.5">
            <label htmlFor="route-google" className="block text-xs font-medium text-ink">
              Google route
            </label>
            <Select
              id="route-google"
              value={draft.provider_routes.google ?? "google_byok"}
              onChange={(v) =>
                setDraft((p) => (p ? {
                  ...p,
                  provider_routes: { ...p.provider_routes, google: v as RouteId },
                } : p))
              }
              options={[
                { value: "google_byok", label: "OpenRouter BYOK (default)" },
                { value: "direct_google", label: "Direct Google API" },
              ]}
            />
          </div>

          <div className="space-y-1.5">
            <label htmlFor="route-anthropic" className="block text-xs font-medium text-ink">
              Anthropic route
            </label>
            <Select
              id="route-anthropic"
              value={draft.provider_routes.anthropic ?? "anthropic_byok"}
              onChange={(v) =>
                setDraft((p) => (p ? {
                  ...p,
                  provider_routes: { ...p.provider_routes, anthropic: v as RouteId },
                } : p))
              }
              options={[
                { value: "anthropic_byok", label: "OpenRouter BYOK (default)" },
                { value: "direct_anthropic", label: "Direct Anthropic API" },
              ]}
            />
          </div>

          <div className="space-y-1.5">
            <label htmlFor="route-embedding" className="block text-xs font-medium text-ink">
              Embedding route ({FIXED_EMBEDDING_MODEL})
            </label>
            <Select
              id="route-embedding"
              value={draft.provider_routes.embedding ?? FIXED_EMBEDDING_DEFAULT_ROUTE}
              onChange={(v) =>
                setDraft((p) => (p ? {
                  ...p,
                  provider_routes: { ...p.provider_routes, embedding: v as RouteId },
                } : p))
              }
              options={[
                { value: "google_byok", label: "OpenRouter BYOK" },
                { value: "direct_google", label: "Direct Google API (default)" },
              ]}
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-4 border-t border-border-subtle pt-4">
          <div>
            <p className="text-xs font-semibold text-ink">Credit fallback (off by default)</p>
            <p className="text-[11px] text-ink-muted">
              Only fall back to explicitly listed funding sources when the preferred credential is missing.
            </p>
          </div>
          <OperatorToggle
            checked={draft.credit_fallback_enabled}
            disabled={!draft.credit_fallback_enabled && draft.credit_fallback_sources.includes("customer_byok")}
            onChange={(next) => setDraft((p) => (p ? { ...p, credit_fallback_enabled: next } : p))}
            size="sm"
            aria-label="Enable credit fallback"
          />
        </div>

        {!draft.credit_fallback_enabled && draft.credit_fallback_sources.includes("customer_byok") && (
          <p className="text-xs text-ink-muted">Remove the existing customer key fallback before enabling credit fallback.</p>
        )}
        {(draft.credit_fallback_enabled || draft.credit_fallback_sources.includes("customer_byok")) && (
          <div className="flex flex-wrap gap-4">
            {(["anril_managed", "customer_byok"] as FundingSourceId[]).map((src) => (
              <label key={src} className="flex cursor-pointer items-center gap-2 text-xs text-ink">
                <input
                  type="checkbox"
                  checked={draft.credit_fallback_sources.includes(src)}
                  disabled={src === "customer_byok" && !draft.credit_fallback_sources.includes(src)}
                  onChange={() =>
                    setDraft((p) => (p ? {
                      ...p,
                      credit_fallback_sources: toggleListItem(p.credit_fallback_sources, src),
                    } : p))
                  }
                  className="h-4 w-4 accent-primary"
                />
                {src === "anril_managed" ? "Anril Managed" : "Existing customer key"}
              </label>
            ))}
          </div>
        )}
      </section>

      {/* Masked Credential References */}
      <section className={`${CARD_CLS} space-y-5`}>
        <div>
          <h3 className="flex items-center gap-2 text-sm font-semibold text-ink">
            <KeyRound size={15} className="text-primary" aria-hidden="true" />
            Masked Credential References
          </h3>
          <p className="mt-0.5 text-xs text-ink-muted">
            Store only server vault pointers and masked last-4 tails. Raw API keys are rejected and never displayed or logged.
          </p>
        </div>

        {credsError ? (
          <p role="alert" className="rounded-xl border border-danger/25 bg-danger/5 px-4 py-3 text-xs text-danger">
            Could not load credential references: {credsError}
          </p>
        ) : creds.length === 0 ? (
          <p className="rounded-xl border border-dashed border-border px-4 py-3 text-xs text-ink-muted">
            No credential references registered yet for this client.
          </p>
        ) : (
          <div className="overflow-x-auto rounded-xl border border-border-subtle">
            <table className="w-full min-w-[640px] text-left text-xs">
              <thead className="bg-surface-mid/70 text-[11px] font-semibold uppercase tracking-wide text-ink-muted">
                <tr>
                  <th className="px-3 py-2">Owner</th>
                  <th className="px-3 py-2">Provider / Route</th>
                  <th className="px-3 py-2">Masked Tail</th>
                  <th className="px-3 py-2">Workspace</th>
                  <th className="px-3 py-2">Isolation</th>
                  <th className="px-3 py-2">Status</th>
                  <th className="px-3 py-2 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border-subtle">
                {creds.map((c) => (
                  <tr key={c.id}>
                    <td className="px-3 py-2 font-medium text-ink">{c.owner_type}</td>
                    <td className="px-3 py-2">
                      <span className="capitalize">{c.provider}</span>{" "}
                      <span className="font-mono text-[11px] text-ink-muted">({c.route_id})</span>
                    </td>
                    <td className="px-3 py-2 font-mono text-ink">{maskSecretValue(c.masked_tail)}</td>
                    <td className="px-3 py-2 text-ink-secondary">{c.workspace_tag || "—"}</td>
                    <td className="px-3 py-2">
                      {c.isolation_verified ? (
                        <span className="inline-flex items-center gap-1 text-success">
                          <CheckCircle2 size={13} aria-hidden="true" /> Verified
                        </span>
                      ) : (
                        <span className="text-amber-700">Unverified</span>
                      )}
                    </td>
                    <td className="px-3 py-2 capitalize">{c.status}</td>
                    <td className="px-3 py-2 text-right">
                      {c.status === "active" && (
                        <button
                          type="button"
                          onClick={() => handleRevokeCredential(c.id)}
                          disabled={revokingId === c.id}
                          className={BTN_DANGER_SM}
                        >
                          <Trash2 size={12} aria-hidden="true" />
                          {revokingId === c.id ? "Revoking…" : "Revoke"}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <form onSubmit={handleAddCredential} className="space-y-3 rounded-xl border border-border-subtle bg-surface-mid/30 p-4">
          <p className="text-xs font-semibold text-ink">Add vault credential reference</p>
          <div className="grid gap-3 md:grid-cols-3">
            <div className="space-y-1">
              <label htmlFor="cred-provider" className="text-[11px] font-medium text-ink">Provider</label>
              <Select
                id="cred-provider"
                value={credProvider}
                onChange={(v) => {
                  const next = v as "openrouter" | "google" | "anthropic";
                  setCredProvider(next);
                  setCredRoute(routeOptionsForProvider(next)[0].value);
                }}
                options={[
                  { value: "openrouter", label: "OpenRouter" },
                  { value: "google", label: "Google" },
                  { value: "anthropic", label: "Anthropic" },
                ]}
              />
            </div>
            <div className="space-y-1">
              <label htmlFor="cred-route" className="text-[11px] font-medium text-ink">Route</label>
              <Select
                id="cred-route"
                value={credRoute}
                onChange={(v) => setCredRoute(v as RouteId)}
                options={routeOptionsForProvider(credProvider)}
              />
            </div>
            <div className="space-y-1 md:col-span-2">
              <label htmlFor="cred-secret-ref" className="text-[11px] font-medium text-ink">
                Vault reference pointer (never a raw API key)
              </label>
              <input
                id="cred-secret-ref"
                value={credSecretRef}
                onChange={(e) => {
                  const val = e.target.value;
                  if (containsPlaintextSecret(val)) {
                    setCredSecretRef("");
                    setCredError("Raw API keys are rejected and cleared immediately. Enter only a vault reference pointer.");
                    return;
                  }
                  setCredError(null);
                  setCredSecretRef(val);
                }}
                placeholder="vault://tenant-id/openrouter-key"
                autoComplete="off"
                spellCheck={false}
                className={INPUT_CLS}
              />
            </div>
            <div className="space-y-1">
              <label htmlFor="cred-tail" className="text-[11px] font-medium text-ink">
                Last 4 chars hint (masked)
              </label>
              <input
                id="cred-tail"
                value={credTailHint}
                onChange={(e) => {
                  const val = e.target.value;
                  if (containsPlaintextSecret(val)) {
                    setCredTailHint("");
                    setCredError("Raw API keys are rejected and cleared immediately. Enter only the last 4 characters.");
                    return;
                  }
                  setCredError(null);
                  setCredTailHint(val.slice(-4));
                }}
                placeholder="1234"
                maxLength={4}
                autoComplete="off"
                className={INPUT_CLS}
              />
            </div>
            <div className="space-y-1 md:col-span-2">
              <label htmlFor="cred-workspace" className="text-[11px] font-medium text-ink">
                Workspace tag (optional)
              </label>
              <input
                id="cred-workspace"
                value={credWorkspaceTag}
                onChange={(e) => {
                  const val = e.target.value;
                  if (containsPlaintextSecret(val)) {
                    setCredWorkspaceTag("");
                    setCredError("Raw API keys are rejected in workspace_tag and cleared immediately. Use a plain label like prod-default.");
                    return;
                  }
                  setCredError(null);
                  setCredWorkspaceTag(val);
                }}
                placeholder="prod-default"
                className={INPUT_CLS}
              />
            </div>
            <label className="flex cursor-pointer items-center gap-2 self-end pb-2 text-xs text-ink">
              <input
                type="checkbox"
                checked={credIsolationVerified}
                onChange={(e) => setCredIsolationVerified(e.target.checked)}
                className="h-4 w-4 accent-primary"
              />
              Isolation verified
            </label>
          </div>
          {credError && (
            <p role="alert" className="text-xs text-danger">
              {credError}
            </p>
          )}
          <div className="flex justify-end">
            <button type="submit" disabled={credSaving} className={BTN_SECONDARY}>
              {credSaving ? "Adding…" : "Add vault reference"}
            </button>
          </div>
        </form>
      </section>

      {/* Spending Safety Controls (safety limits only — NO billing/invoicing) */}
      <section className={`${CARD_CLS} space-y-4`}>
        <div>
          <h3 className="text-sm font-semibold text-ink">Spending Safety Controls</h3>
          <p className="text-xs text-ink-muted">
            Hard safety caps and alert thresholds in USD (stored internally as picodollars). This is not customer billing or invoicing.
          </p>
        </div>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div className="space-y-1">
            <label htmlFor="spend-daily" className="text-xs font-medium text-ink">Daily limit (USD)</label>
            <input
              id="spend-daily"
              type="number"
              min={0}
              step="0.01"
              value={dailyUsd}
              onChange={(e) => setDailyUsd(e.target.value)}
              placeholder="No limit"
              className={INPUT_CLS}
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="spend-monthly" className="text-xs font-medium text-ink">Monthly limit (USD)</label>
            <input
              id="spend-monthly"
              type="number"
              min={0}
              step="0.01"
              value={monthlyUsd}
              onChange={(e) => setMonthlyUsd(e.target.value)}
              placeholder="No limit"
              className={INPUT_CLS}
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="spend-emergency" className="text-xs font-medium text-ink">
              Emergency allowance (USD)
            </label>
            <input
              id="spend-emergency"
              type="number"
              min={0}
              step="0.01"
              value={emergencyUsd}
              onChange={(e) => setEmergencyUsd(e.target.value)}
              placeholder="0"
              className={INPUT_CLS}
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="spend-tz" className="text-xs font-medium text-ink">Budget timezone</label>
            <input
              id="spend-tz"
              value={draft.budget_timezone}
              onChange={(e) => setDraft((p) => (p ? { ...p, budget_timezone: e.target.value } : p))}
              placeholder="UTC"
              className={INPUT_CLS}
            />
          </div>
          <div className="space-y-1 sm:col-span-2">
            <label htmlFor="spend-thresholds" className="text-xs font-medium text-ink">
              Alert thresholds (%)
            </label>
            <input
              id="spend-thresholds"
              value={thresholdsText}
              onChange={(e) => setThresholdsText(e.target.value)}
              placeholder="80, 95, 100"
              className={INPUT_CLS}
            />
          </div>
          <div className="space-y-1 sm:col-span-2">
            <label htmlFor="spend-channels" className="text-xs font-medium text-ink">
              Alert channels (comma-separated)
            </label>
            <input
              id="spend-channels"
              value={channelsText}
              onChange={(e) => setChannelsText(e.target.value)}
              placeholder="email, ops-alerts"
              className={INPUT_CLS}
            />
          </div>
        </div>
      </section>

      {/* Stuck Holds & Parked Jobs Recovery */}
      <section className={`${CARD_CLS} space-y-4`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-ink">Stuck Holds &amp; Parked Jobs</h3>
            <p className="text-xs text-ink-muted">
              Auditable recovery actions for unresolved provider charges and interrupted memory write turns.
            </p>
          </div>
          <button type="button" onClick={loadStuck} className={BTN_SECONDARY}>
            <RefreshCw size={13} aria-hidden="true" />
            Refresh queue
          </button>
        </div>

        {stuckNote && (
          <p className="rounded-xl border border-border-subtle bg-surface-mid/50 px-3 py-2.5 text-xs text-ink-secondary">
            {stuckNote}
          </p>
        )}

        {stuck && (
          <div className="grid gap-4 lg:grid-cols-2">
            <div className="space-y-2 rounded-xl border border-border-subtle p-3">
              <p className="text-xs font-semibold text-ink">
                Unresolved charges ({stuck.charges.length})
              </p>
              {stuck.charges.length === 0 ? (
                <p className="text-xs text-ink-muted">No unresolved charges blocking this client.</p>
              ) : (
                <ul className="space-y-2">
                  {stuck.charges.map((ch) => (
                    <li
                      key={ch.id}
                      className="flex items-center justify-between gap-3 rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-xs"
                    >
                      <div className="min-w-0">
                        <p className="font-mono font-semibold text-amber-900">Charge #{ch.id}</p>
                        <p className="truncate text-[11px] text-amber-800">
                          {ch.reason || ch.model || "Unconfirmed provider response"}
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={() => handleAcceptCharge(ch.id)}
                        disabled={recoveringKey === `charge:${ch.id}`}
                        className={BTN_SECONDARY}
                      >
                        {recoveringKey === `charge:${ch.id}` ? "Accepting…" : "Accept charge"}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="space-y-2 rounded-xl border border-border-subtle p-3">
              <p className="text-xs font-semibold text-ink">
                Parked memory turns ({stuck.turns.length})
              </p>
              {stuck.turns.length === 0 ? (
                <p className="text-xs text-ink-muted">No parked turns waiting for manual retry.</p>
              ) : (
                <ul className="space-y-2">
                  {stuck.turns.map((turn) => (
                    <li
                      key={turn.seq}
                      className="flex items-center justify-between gap-3 rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-xs"
                    >
                      <div className="min-w-0">
                        <p className="font-mono font-semibold text-amber-900">Turn #{turn.seq}</p>
                        <p className="truncate text-[11px] text-amber-800">
                          {turn.code || "interrupted"} · retrying may pay twice
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={() => handleRetryTurn(turn.seq)}
                        disabled={recoveringKey === `turn:${turn.seq}`}
                        className={BTN_SECONDARY}
                      >
                        {recoveringKey === `turn:${turn.seq}` ? "Retrying…" : "Retry turn"}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
