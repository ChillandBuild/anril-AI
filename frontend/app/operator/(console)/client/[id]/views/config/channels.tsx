"use client";
import { AlertTriangle, Loader2, RadioTower, Shield, Smartphone } from "lucide-react";
import { SmsConnectionPanel } from "../SmsConnectionPanel";
import { BulkCallsView } from "../bulk-calls";
import { StaffAttendanceView } from "../staff-attendance";
import { statusBadge } from "./badges";
import { CRED_KEYS_HANDLED_ELSEWHERE, CRED_LABELS, type ConfigData } from "./constants";
import type { ClientConfig } from "./useClientConfig";

export function ChannelsTab({ c, config }: { c: ClientConfig; config: ConfigData }) {
  const { tenantId, provider, providerSaving, pendingProvider, setPendingProvider, updateProvider, enabledFeatures, featureSaving, toggleSms } = c;
  const pendingProviderCopy = pendingProvider === "sim_basic"
    ? {
        title: "Switch to SIM Basic?",
        description: "This client will use mobile SIM calling with manual call wrap-up. Cloud Telephony agent credentials, automatic recordings, and exact provider call duration will no longer drive new calls.",
        confirm: "Switch to SIM Basic",
      }
    : {
        title: "Switch to Cloud Telephony?",
        description: "This client will use Cloud Telephony click-to-call. Telecallers need Cloud Telephony User ID/password, and recordings/durations come from Cloud Telephony webhooks.",
        confirm: "Switch to Cloud Telephony",
      };

  return (
    <div className="space-y-6">
      <SmsConnectionPanel tenantId={tenantId} enabled={enabledFeatures.includes("sms")} featureSaving={featureSaving} onToggle={(enabled) => void toggleSms(enabled)} />
      {/* Calling Provider */}
      <div>
        <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
          <RadioTower size={16} className="text-ink-muted" />
          Calling Provider
        </h3>
        <div className="grid gap-4 md:grid-cols-2">
          {[
            {
              id: "telecmi" as const,
              title: "Cloud Telephony",
              desc: "API calling with automatic call logs, duration, recordings, and webhooks.",
              icon: RadioTower,
            },
            {
              id: "sim_basic" as const,
              title: "SIM Basic",
              desc: "Mobile SIM calling with manual wrap-up, duration, and notes.",
              icon: Smartphone,
            },
          ].map((option) => {
            const Icon = option.icon;
            const selected = provider?.calling_provider === option.id;
            const saving = providerSaving === option.id;
            return (
              <button
                key={option.id}
                type="button"
                onClick={() => {
                  if (provider?.calling_provider !== option.id) setPendingProvider(option.id);
                }}
                disabled={!!providerSaving}
                className={`rounded-card border p-4 text-left shadow-sm transition-all ${
                  selected
                    ? "border-primary bg-primary-light text-ink ring-1 ring-primary/10"
                    : "border-border bg-white hover:border-primary-muted"
                } ${providerSaving ? "opacity-70" : ""}`}
              >
                <div className="flex items-start gap-3">
                  <div className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl ${selected ? "bg-white text-primary" : "bg-surface-mid text-ink-muted"}`}>
                    {saving ? <Loader2 size={18} className="animate-spin" /> : <Icon size={18} />}
                  </div>
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <p className="text-sm font-semibold text-ink">{option.title}</p>
                      {selected && statusBadge("configured")}
                    </div>
                    <p className="mt-1 text-xs leading-relaxed text-ink-muted">{option.desc}</p>
                  </div>
                </div>
              </button>
            );
          })}
        </div>
      </div>

      <BulkCallsView tenantId={tenantId} />

      <StaffAttendanceView tenantId={tenantId} />

      {pendingProvider && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm">
          <div className="w-full max-w-md rounded-card bg-white p-6 shadow-xl">
            <div className="flex items-start gap-3">
              <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-warning/10 text-warning">
                <AlertTriangle size={20} />
              </div>
              <div>
                <h3 className="text-lg font-bold text-ink">{pendingProviderCopy.title}</h3>
                <p className="mt-2 text-sm leading-relaxed text-ink-secondary">{pendingProviderCopy.description}</p>
              </div>
            </div>
            <div className="mt-6 flex gap-3">
              <button
                type="button"
                onClick={() => setPendingProvider(null)}
                disabled={!!providerSaving}
                className="flex-1 rounded-xl border border-border px-4 py-2.5 text-sm font-medium text-ink-secondary transition-colors hover:bg-surface-mid disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={async () => {
                  const next = pendingProvider;
                  await updateProvider(next);
                  setPendingProvider(null);
                }}
                disabled={!!providerSaving}
                className="flex-1 rounded-xl bg-primary px-4 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-primary/90 disabled:opacity-50"
              >
                {providerSaving ? <Loader2 size={16} className="mx-auto animate-spin" /> : pendingProviderCopy.confirm}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Messaging Channels */}
      <div>
        <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
          <Shield size={16} className="text-ink-muted" />
          Messaging Channels
        </h3>
        <div className="grid grid-cols-2 gap-4">
          {Object.entries(config.credentials_status)
            .filter(([provider]) => !CRED_KEYS_HANDLED_ELSEWHERE.has(provider))
            .map(([provider, status]) => (
              <div key={provider} className="bg-white rounded-card border border-border p-4 shadow-sm">
                <div className="flex items-center justify-between">
                  <p className="text-sm font-medium text-ink">{CRED_LABELS[provider] || provider}</p>
                  {statusBadge(status)}
                </div>
              </div>
          ))}
        </div>
      </div>
    </div>
  );
}
