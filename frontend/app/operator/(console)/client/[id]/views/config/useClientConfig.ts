"use client";
import { useEffect, useState } from "react";
import useSWR from "swr";
import { toast } from "sonner";
import { getOperatorSms, operatorFetch } from "@/lib/operator";
import {
  AI_PROVIDERS, IDLE_CLOSE_DAYS_DEFAULT, IDLE_CLOSE_DAYS_MAX, IDLE_CLOSE_DAYS_MIN,
  OWNER_WHATSAPP_MODES, REPLY_LANGUAGE_MODES, SHOP_ORDER_MODES, REPLY_MODELS, RETRIEVAL_MODES,
  type AiProviderKey, type AstroBridgeFieldKey, type AutoReplyMaster, type CallingProviderData, type ConfigData,
  type MediaRecommendationSettingKey, type OwnerWhatsappMode, type ReplyLanguageMode, type ReplyModelId, type RetrievalMode, type ShopOrderMode, type VoiceSettingKey,
} from "./constants";
import { checklistRows, unsavedFields, type ChecklistRow } from "./setup";

/** Everything the Configuration tabs read and save for one client. Every switch saves at once;
 *  typed boxes wait in drafts until the Save bar sends them. */
export function useClientConfig(tenantId: string) {
  const [config, setConfig] = useState<ConfigData | null>(null);
  const [provider, setProvider] = useState<CallingProviderData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [providerSaving, setProviderSaving] = useState<"telecmi" | "sim_basic" | null>(null);
  const [pendingProvider, setPendingProvider] = useState<"telecmi" | "sim_basic" | null>(null);
  const [retrievalSaving, setRetrievalSaving] = useState<RetrievalMode | null>(null);
  const [replyLanguageSaving, setReplyLanguageSaving] = useState<ReplyLanguageMode | null>(null);
  const [ownerWhatsappSaving, setOwnerWhatsappSaving] = useState<OwnerWhatsappMode | null>(null);
  const [shopOrderSaving, setShopOrderSaving] = useState<ShopOrderMode | null>(null);
  // Which Auto-Reply switch is saving: a master key, or "<source>:<ai|template>".
  const [autoReplySaving, setAutoReplySaving] = useState<string | null>(null);
  const [idleCloseDraft, setIdleCloseDraft] = useState<string | null>(null);
  const [voiceReplySaving, setVoiceReplySaving] = useState(false);
  const [voiceSettingSaving, setVoiceSettingSaving] = useState<VoiceSettingKey | null>(null);
  const [mediaRecommendationSaving, setMediaRecommendationSaving] = useState<MediaRecommendationSettingKey | null>(null);
  const [apiKeyDrafts, setApiKeyDrafts] = useState<Record<AiProviderKey, string>>({ gemini: "", jina: "" });
  const [replyModelSaving, setReplyModelSaving] = useState<ReplyModelId | null>(null);
  const [enabledFeatures, setEnabledFeatures] = useState<string[]>([]);
  const [newFeatureKey, setNewFeatureKey] = useState("");
  const [featureSaving, setFeatureSaving] = useState(false);
  const [astroBridgeDrafts, setAstroBridgeDrafts] = useState<Record<AstroBridgeFieldKey, string>>({
    astro_bridge_url: "", astro_bridge_api_key: "",
  });

  const [savingAll, setSavingAll] = useState(false);
  // Only for the checklist. Each may fail on its own without blocking the page.
  const [knowledgeState, setKnowledgeState] = useState<string | null>(null);
  const [teamCount, setTeamCount] = useState<number | null>(null);
  const sms = useSWR(["operator:sms", tenantId], () => getOperatorSms(tenantId));

  async function updateRetrievalMode(mode: RetrievalMode) {
    if (!config || config.settings.kb_retrieval_mode === mode) return;
    setRetrievalSaving(mode);
    setError(null);
    try {
      await operatorFetch<{ status: string }>(
        `/api/v1/operator/clients/${tenantId}/config`,
        {
          method: "PATCH",
          body: JSON.stringify({
            settings: { kb_retrieval_mode: mode }
          })
        }
      );
      setConfig((prev) => prev && { ...prev, settings: { ...prev.settings, kb_retrieval_mode: mode } });
      toast.success(`Knowledge search mode set to "${RETRIEVAL_MODES.find(m => m.id === mode)?.label}".`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to update knowledge search mode");
      toast.error("Failed to update search mode. Please try again.");
    } finally {
      setRetrievalSaving(null);
    }
  }

  async function updateReplyLanguageMode(mode: ReplyLanguageMode) {
    if (!config || config.settings.reply_language_mode === mode) return;
    setReplyLanguageSaving(mode);
    setError(null);
    try {
      await operatorFetch<{ status: string }>(
        `/api/v1/operator/clients/${tenantId}/config`,
        {
          method: "PATCH",
          body: JSON.stringify({
            settings: { reply_language_mode: mode }
          })
        }
      );
      setConfig((prev) => prev && { ...prev, settings: { ...prev.settings, reply_language_mode: mode } });
      toast.success(`Reply language set to "${REPLY_LANGUAGE_MODES.find(m => m.id === mode)?.label}".`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to update reply language");
      toast.error("Failed to update reply language. Please try again.");
    } finally {
      setReplyLanguageSaving(null);
    }
  }

  async function updateShopOrderMode(mode: ShopOrderMode) {
    if (!config || (config.settings.shop_order_mode ?? "web") === mode) return;
    setShopOrderSaving(mode);
    setError(null);
    try {
      await operatorFetch<{ status: string }>(
        `/api/v1/operator/clients/${tenantId}/config`,
        { method: "PATCH", body: JSON.stringify({ settings: { shop_order_mode: mode } }) },
      );
      setConfig((prev) => prev && { ...prev, settings: { ...prev.settings, shop_order_mode: mode } });
      toast.success(`Customers now order by ${SHOP_ORDER_MODES.find((m) => m.id === mode)?.label}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to update how customers order");
      toast.error("Failed to update how customers order. Please try again.");
    } finally {
      setShopOrderSaving(null);
    }
  }

  async function updateOwnerWhatsappMode(mode: OwnerWhatsappMode) {
    if (!config || config.settings.owner_whatsapp_mode === mode) return;
    setOwnerWhatsappSaving(mode);
    setError(null);
    try {
      await operatorFetch<{ mode: OwnerWhatsappMode }>(
        `/api/v1/operator/clients/${tenantId}/owner-whatsapp`,
        { method: "PATCH", body: JSON.stringify({ mode }) },
      );
      setConfig((prev) => prev && { ...prev, settings: { ...prev.settings, owner_whatsapp_mode: mode } });
      setEnabledFeatures((prev) => mode === "off"
        ? prev.filter((f) => f !== "owner_whatsapp")
        : [...prev.filter((f) => f !== "owner_whatsapp"), "owner_whatsapp"]);
      toast.success(`Anril in WhatsApp set to ${OWNER_WHATSAPP_MODES.find((m) => m.id === mode)?.label}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to update Anril in WhatsApp");
      toast.error("Failed to update Anril in WhatsApp. Please try again.");
    } finally {
      setOwnerWhatsappSaving(null);
    }
  }

  async function saveIdleCloseDays() {
    if (!config || idleCloseDraft === null) return;
    const days = Number(idleCloseDraft);
    if (!Number.isInteger(days) || days < IDLE_CLOSE_DAYS_MIN || days > IDLE_CLOSE_DAYS_MAX) {
      toast.error(`Enter a whole number from ${IDLE_CLOSE_DAYS_MIN} to ${IDLE_CLOSE_DAYS_MAX}.`);
      return;
    }
    try {
      await operatorFetch<{ status: string }>(
        `/api/v1/operator/clients/${tenantId}/config`,
        {
          method: "PATCH",
          body: JSON.stringify({
            settings: { deal_idle_close_days: String(days) }
          })
        }
      );
      setConfig((prev) => prev && { ...prev, settings: { ...prev.settings, deal_idle_close_days: days } });
      setIdleCloseDraft(null);
      toast.success(`Unpaid deals now close after ${days} idle days.`);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Failed to update the idle-close setting.");
    }
  }

  async function updateReplyModel(model: ReplyModelId) {
    if (!config || config.settings.ai_reply_model === model) return;
    setReplyModelSaving(model);
    setError(null);
    try {
      await operatorFetch<{ status: string }>(
        `/api/v1/operator/clients/${tenantId}/config`,
        {
          method: "PATCH",
          body: JSON.stringify({
            settings: { ai_reply_model: model }
          })
        }
      );
      setConfig((prev) => prev && { ...prev, settings: { ...prev.settings, ai_reply_model: model } });
      toast.success(`Conversational reply model set to "${REPLY_MODELS.find(m => m.id === model)?.label}".`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to update reply model");
      toast.error("Failed to update reply model. Please try again.");
    } finally {
      setReplyModelSaving(null);
    }
  }

  async function updateAutoReply(key: AutoReplyMaster, enabled: boolean) {
    // No early-return-if-unchanged guard here: the displayed value can be stale relative
    // to the DB (e.g. a never-configured tenant defaults to enabled on the backend but a
    // naive `== "true"` read shows Off) -- a guard keyed off that display would silently
    // no-op the very click meant to fix it. Live-confirmed 2026-07-17: this was exactly
    // why clicking "Off" for a never-configured tenant sent no request at all.
    if (!config) return;
    const name = key === "ai_auto_reply_enabled" ? "AI replies" : "Instant templates";
    setAutoReplySaving(key);
    setError(null);
    try {
      await operatorFetch<{ status: string }>(
        `/api/v1/operator/clients/${tenantId}/config`,
        {
          method: "PATCH",
          body: JSON.stringify({
            settings: { [key]: enabled }
          })
        }
      );
      setConfig((prev) => prev && { ...prev, settings: { ...prev.settings, [key]: enabled } });
      toast.success(`${name} ${enabled ? "on" : "off"} for this client.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : `Failed to update ${name}`);
      toast.error(`Failed to update ${name}.`);
    } finally {
      setAutoReplySaving(null);
    }
  }

  async function updateAutoReplySource(sourceKey: string, field: "ai" | "template", enabled: boolean) {
    if (!config?.auto_reply_sources) return;
    const rows = config.auto_reply_sources.map((r) => (r.key === sourceKey ? { ...r, [field]: enabled } : r));
    // Stored as {source: {ai|template: false}}; a missing switch means on.
    const flags: Record<string, Partial<Record<"ai" | "template", boolean>>> = {};
    for (const r of rows) {
      for (const f of ["ai", "template"] as const) {
        if (r[f] === false) flags[r.key] = { ...flags[r.key], [f]: false };
      }
    }
    const row = rows.find((r) => r.key === sourceKey);
    const what = `${row?.label ?? sourceKey} ${field === "ai" ? "AI replies" : "instant template"}`;
    setAutoReplySaving(`${sourceKey}:${field}`);
    setError(null);
    try {
      await operatorFetch<{ status: string }>(`/api/v1/operator/clients/${tenantId}/config`, {
        method: "PATCH",
        body: JSON.stringify({ settings: { auto_reply_sources: JSON.stringify(flags) } }),
      });
      setConfig((prev) => prev && { ...prev, auto_reply_sources: rows });
      toast.success(`${what} ${enabled ? "on" : "off"} for this client.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : `Failed to update ${what}`);
      toast.error(`Failed to update ${what}.`);
    } finally {
      setAutoReplySaving(null);
    }
  }

  async function updateVoiceReplies(enabled: boolean) {
    // Same reasoning as updateAutoReply -- no stale-display guard, always send the PATCH.
    if (!config) return;
    setVoiceReplySaving(true);
    setError(null);
    try {
      await operatorFetch<{ status: string }>(
        `/api/v1/operator/clients/${tenantId}/config`,
        {
          method: "PATCH",
          body: JSON.stringify({
            settings: { ai_voice_reply_enabled: enabled }
          })
        }
      );
      setConfig((prev) => prev && { ...prev, settings: { ...prev.settings, ai_voice_reply_enabled: enabled } });
      toast.success(enabled ? "AI voice replies enabled for this client." : "AI voice replies disabled for this client.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to update AI voice replies");
      toast.error("Failed to update AI voice replies.");
    } finally {
      setVoiceReplySaving(false);
    }
  }

  async function updateVoiceSetting(key: VoiceSettingKey, value: string) {
    if (!config || (config.settings[key] ?? "") === value) return;
    setVoiceSettingSaving(key);
    setError(null);
    try {
      await operatorFetch<{ status: string }>(
        `/api/v1/operator/clients/${tenantId}/config`,
        {
          method: "PATCH",
          body: JSON.stringify({
            settings: { [key]: value }
          })
        }
      );
      setConfig((prev) => prev && { ...prev, settings: { ...prev.settings, [key]: value } });
      toast.success("AI voice reply setting updated.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to update AI voice reply setting");
      toast.error("Failed to update AI voice reply setting.");
    } finally {
      setVoiceSettingSaving(null);
    }
  }

  async function updateMediaRecommendationSetting(key: MediaRecommendationSettingKey, value: string | boolean) {
    if (!config || (config.settings[key] ?? "") === value) return;
    setMediaRecommendationSaving(key);
    setError(null);
    try {
      await operatorFetch<{ status: string }>(
        `/api/v1/operator/clients/${tenantId}/config`,
        {
          method: "PATCH",
          body: JSON.stringify({
            settings: { [key]: value }
          })
        }
      );
      setConfig((prev) => prev && { ...prev, settings: { ...prev.settings, [key]: value } });
      toast.success("AI media recommendation setting updated.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to update AI media recommendation setting");
      toast.error("Failed to update AI media recommendation setting.");
    } finally {
      setMediaRecommendationSaving(null);
    }
  }

  async function updateProviderApiKey(provider: AiProviderKey) {
    const meta = AI_PROVIDERS.find((p) => p.key === provider)!;
    const value = apiKeyDrafts[provider].trim();
    if (!config || !value) return;
    try {
      await operatorFetch<{ status: string }>(
        `/api/v1/operator/clients/${tenantId}/config`,
        {
          method: "PATCH",
          body: JSON.stringify({ settings: { [meta.settingKey]: value } })
        }
      );
      setApiKeyDrafts((prev) => ({ ...prev, [provider]: "" }));
      setConfig((prev) => prev && { ...prev, credentials_status: { ...prev.credentials_status, [meta.credKey]: "configured" } });
      toast.success(`${meta.label} API key saved.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : `Failed to update ${meta.label} API key`);
      toast.error(`Failed to update ${meta.label} API key.`);
    }
  }

  useEffect(() => {
    Promise.all([
      operatorFetch<ConfigData>(`/api/v1/operator/clients/${tenantId}/config`),
      operatorFetch<CallingProviderData>(`/api/v1/operator/clients/${tenantId}/calling-provider`),
      operatorFetch<{ tenant: { enabled_features: string[] } }>(`/api/v1/operator/clients/${tenantId}/overview`),
    ])
      .then(([configData, providerData, overviewData]) => {
        setConfig(configData);
        setProvider(providerData);
        setEnabledFeatures(overviewData.tenant.enabled_features || []);
      })
      .catch(e => setError(e instanceof Error ? e.message : "Failed to load config"))
      .finally(() => setLoading(false));

    operatorFetch<{ modules: { key: string; state: string }[] }>(`/api/v1/operator/clients/${tenantId}/modules`)
      .then((d) => setKnowledgeState(d.modules.find((m) => m.key === "knowledge")?.state ?? null))
      .catch(() => setKnowledgeState(null));
    operatorFetch<{ callers: { role: string; active: boolean }[] }>(`/api/v1/operator/clients/${tenantId}/team`)
      .then((d) => setTeamCount(d.callers.filter((m) => m.active && m.role !== "owner").length))
      .catch(() => setTeamCount(null));
  }, [tenantId]);

  async function addCustomFeature() {
    const key = newFeatureKey.trim().toLowerCase();
    if (!key) return;
    if (!/^[a-z0-9._-]+$/.test(key)) {
      toast.error("Feature keys can only contain lowercase letters, numbers, dots, underscores and hyphens.");
      return;
    }
    if (enabledFeatures.includes(key)) {
      toast.error(`"${key}" is already enabled for this client.`);
      return;
    }
    setFeatureSaving(true);
    try {
      const updated = [...enabledFeatures, key];
      await operatorFetch<{ enabled_features: string[] }>(
        `/api/v1/operator/clients/${tenantId}/features`,
        { method: "PATCH", body: JSON.stringify({ features: updated }) },
      );
      setEnabledFeatures(updated);
      setNewFeatureKey("");
      toast.success(`"${key}" enabled for this client.`);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Failed to add feature flag");
    } finally {
      setFeatureSaving(false);
    }
  }

  async function toggleSms(enabled: boolean) {
    setFeatureSaving(true);
    try {
      const updated = enabled ? [...enabledFeatures.filter((feature) => feature !== "sms"), "sms"] : enabledFeatures.filter((feature) => feature !== "sms");
      const data = await operatorFetch<{ enabled_features: string[] }>(`/api/v1/operator/clients/${tenantId}/features`, {
        method: "PATCH", body: JSON.stringify({ features: updated }),
      });
      setEnabledFeatures(data.enabled_features);
      toast.success(enabled ? "SMS enabled." : "SMS disabled.");
    } catch (err) { toast.error(err instanceof Error ? err.message : "Couldn't update SMS access."); }
    finally { setFeatureSaving(false); }
  }

  async function removeCustomFeature(key: string) {
    setFeatureSaving(true);
    try {
      const updated = enabledFeatures.filter(f => f !== key);
      await operatorFetch<{ enabled_features: string[] }>(
        `/api/v1/operator/clients/${tenantId}/features`,
        { method: "PATCH", body: JSON.stringify({ features: updated }) },
      );
      setEnabledFeatures(updated);
      toast.success(`"${key}" disabled for this client.`);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Failed to remove feature flag");
    } finally {
      setFeatureSaving(false);
    }
  }

  async function refreshConfig() {
    setConfig(await operatorFetch<ConfigData>(`/api/v1/operator/clients/${tenantId}/config`));
  }

  async function saveAstroBridgeField(key: AstroBridgeFieldKey) {
    const value = astroBridgeDrafts[key].trim();
    if (!value) return;
    try {
      await operatorFetch<{ status: string }>(
        `/api/v1/operator/clients/${tenantId}/config`,
        { method: "PATCH", body: JSON.stringify({ settings: { [key]: value } }) },
      );
      setAstroBridgeDrafts((prev) => ({ ...prev, [key]: "" }));
      // Refetch rather than guess: the aggregate "astro_bridge" status depends on all
      // 3 fields, and this component only tracks drafts for the one just saved.
      await refreshConfig();
      toast.success("Partner integration field saved.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to save partner app field");
      toast.error("Failed to save partner app field.");
    }
  }

  async function updateProvider(callingProvider: "telecmi" | "sim_basic") {
    if (!provider || provider.calling_provider === callingProvider) return;
    setProviderSaving(callingProvider);
    setError(null);
    try {
      const saved = await operatorFetch<{ tenant_id: string; calling_provider: "telecmi" | "sim_basic" }>(
        `/api/v1/operator/clients/${tenantId}/calling-provider`,
        { method: "PATCH", body: JSON.stringify({ calling_provider: callingProvider }) },
      );
      setProvider({ ...provider, calling_provider: saved.calling_provider });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to update calling provider");
    } finally {
      setProviderSaving(null);
    }
  }

  const unsaved = unsavedFields(
    { ...apiKeyDrafts, ...astroBridgeDrafts, idleClose: idleCloseDraft },
    config?.settings.deal_idle_close_days ?? IDLE_CLOSE_DAYS_DEFAULT,
  );

  // Same requests as the old per-box Save buttons, one after another. A box that fails keeps
  // its text, so it stays listed in the Save bar.
  async function saveAll() {
    setSavingAll(true);
    setError(null); // once per click, so a later box that saves cannot hide an earlier one's error
    try {
      for (const { id } of unsaved) {
        if (id === "idleClose") await saveIdleCloseDays();
        else if (id === "gemini" || id === "jina") await updateProviderApiKey(id);
        else await saveAstroBridgeField(id);
      }
    } finally {
      setSavingAll(false);
    }
  }

  function discardAll() {
    setApiKeyDrafts({ gemini: "", jina: "" });
    setAstroBridgeDrafts({ astro_bridge_url: "", astro_bridge_api_key: "" });
    setIdleCloseDraft(null);
  }

  const smsOn = enabledFeatures.includes("sms");
  const checklist: ChecklistRow[] = config
    ? checklistRows({
        credentials: config.credentials_status,
        aiReplyOn: config.settings.ai_auto_reply_enabled,
        smsConnected: smsOn ? sms.data?.connected ?? null : false,
        telecallingOn: provider?.telecalling_enabled ?? false,
        callingProvider: provider?.calling_provider ?? null,
        knowledgeState,
        teamCount,
      })
    : [];

  return {
    tenantId, config, provider, loading, error, setError, enabledFeatures, checklist,
    unsaved, savingAll, saveAll, discardAll, refreshConfig,
    providerSaving, pendingProvider, setPendingProvider, updateProvider,
    retrievalSaving, updateRetrievalMode, replyLanguageSaving, updateReplyLanguageMode,
    ownerWhatsappSaving, updateOwnerWhatsappMode, shopOrderSaving, updateShopOrderMode,
    autoReplySaving, updateAutoReply, updateAutoReplySource,
    voiceReplySaving, updateVoiceReplies, voiceSettingSaving, updateVoiceSetting,
    mediaRecommendationSaving, updateMediaRecommendationSetting,
    idleCloseDraft, setIdleCloseDraft,
    apiKeyDrafts, setApiKeyDrafts, replyModelSaving, updateReplyModel,
    astroBridgeDrafts, setAstroBridgeDrafts,
    newFeatureKey, setNewFeatureKey, featureSaving, addCustomFeature, removeCustomFeature, toggleSms,
  };
}

export type ClientConfig = ReturnType<typeof useClientConfig>;
