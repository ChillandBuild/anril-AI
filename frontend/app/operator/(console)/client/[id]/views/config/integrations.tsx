"use client";
import { AlertTriangle, CheckCircle2, Link2, Loader2, Sparkles } from "lucide-react";
import { SavedLine, statusBadge } from "./badges";
import { AI_PROVIDERS, ASTRO_BRIDGE_FIELDS, REPLY_MODELS, type ConfigData } from "./constants";
import { PartnerSecretBox } from "./partner-secret";
import type { ClientConfig } from "./useClientConfig";

type PartnerApp = NonNullable<ConfigData["partner_app"]>;

// The secret alone lets a partner app send; URL + API key only add expert hand-off.
function partnerBadge(p: PartnerApp) {
  const pill = "inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium";
  if (!p.secret_set) return statusBadge("not_configured");
  if (p.url_set && p.api_key_set) {
    return <span className={`${pill} bg-success/10 text-success`}><CheckCircle2 size={12} /> Sending + hand-off</span>;
  }
  if (!p.url_set && !p.api_key_set) {
    return <span className={`${pill} bg-success/10 text-success`}><CheckCircle2 size={12} /> Ready to send</span>;
  }
  return (
    <span className={`${pill} bg-warning/10 text-warning`} title="Expert hand-off needs both the base URL and the API key.">
      <AlertTriangle size={12} /> Hand-off incomplete
    </span>
  );
}

export function IntegrationsTab({ c, config }: { c: ClientConfig; config: ConfigData }) {
  const { tenantId, refreshConfig, apiKeyDrafts, setApiKeyDrafts, apiKeySaving, replyModelSaving, updateReplyModel, astroBridgeDrafts, setAstroBridgeDrafts, astroBridgeSaving } = c;

  return (
    <div className="space-y-6">
      {/* AI Integrations */}
      <div>
        <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
          <Sparkles size={16} className="text-ink-muted" />
          AI Integrations
        </h3>
        <p className="mb-4 text-xs leading-relaxed text-ink-muted">
          Replies run on Gemini, with this client&apos;s own API key — there is no shared platform key. The highlighted model generates auto-replies, reengagement messages, and product-recommendation replies. The same key also writes template drafts (Write with AI in Create Template). If Google fails on that model, the same message is tried once on the other one.
        </p>
        <div className="flex flex-col gap-5">
          {AI_PROVIDERS.map((providerMeta) => {
            const status = config.credentials_status[providerMeta.credKey] || "not_configured";
            const draft = apiKeyDrafts[providerMeta.key];
            const savingKey = apiKeySaving === providerMeta.key;
            const models = REPLY_MODELS.filter((m) => m.provider === providerMeta.key);
            return (
              <div key={providerMeta.key} className="rounded-card border border-border bg-white p-4 shadow-sm">
                <div className="flex items-center justify-between mb-3">
                  <p className="text-sm font-semibold text-ink">{providerMeta.label}</p>
                  {statusBadge(status)}
                </div>
                <div className="flex flex-col gap-3 md:flex-row md:items-end mb-4">
                  <label className="block min-w-0 flex-1">
                    <span className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-ink-muted">
                      <Sparkles size={13} /> {providerMeta.label} API Key
                    </span>
                    <input
                      type="password"
                      value={draft}
                      onChange={(e) => setApiKeyDrafts((prev) => ({ ...prev, [providerMeta.key]: e.target.value }))}
                      placeholder={status === "configured" ? "Configured — enter a new key to replace" : `Paste this client's ${providerMeta.label} API key`}
                      disabled={savingKey}
                      className="w-full rounded-xl border border-border bg-white px-3 py-2 text-sm text-ink outline-none transition-colors placeholder:text-ink-muted focus:border-primary disabled:opacity-60"
                    />
                  </label>
                </div>
                {providerMeta.key === "jina" && status !== "configured" && (
                  <p className="mb-3 flex items-start gap-1.5 text-xs text-warning">
                    <AlertTriangle size={13} className="mt-0.5 shrink-0" />
                    No Jina key: this client&apos;s knowledge files are not searchable (Anril pastes all files into every reply).
                  </p>
                )}
                {models.length === 0 ? (
                  <p className="text-xs leading-relaxed text-ink-muted">{providerMeta.note}</p>
                ) : (
                <div className="grid gap-3 md:grid-cols-2">
                  {models.map((option) => {
                    const selected = config.settings.ai_reply_model === option.id;
                    const saving = replyModelSaving === option.id;
                    return (
                      <button
                        key={option.id}
                        type="button"
                        onClick={() => updateReplyModel(option.id)}
                        disabled={!!replyModelSaving || selected}
                        className={`rounded-card border p-3 text-left shadow-sm transition-all ${
                          selected
                            ? "border-primary bg-primary-light text-ink ring-1 ring-primary/10"
                            : "border-border bg-white hover:border-primary-muted"
                        } ${replyModelSaving && !saving ? "opacity-70" : ""} disabled:cursor-default`}
                      >
                        <div className="flex items-center gap-2 justify-between">
                          <p className="text-sm font-semibold text-ink">{option.label}</p>
                          {saving && <Loader2 size={14} className="animate-spin text-primary" />}
                          {selected && !saving && (
                            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-[10px] font-medium bg-success/10 text-success">
                              Active
                            </span>
                          )}
                        </div>
                        <p className="mt-1 text-xs leading-relaxed text-ink-muted">{option.desc}</p>
                      </button>
                    );
                  })}
                </div>
                )}
              </div>
            );
          })}
        </div>
      </div>

      {/* Partner integration (settings keys keep their original astro_bridge_* names) */}
      <div>
        <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
          <Link2 size={16} className="text-ink-muted" />
          Partner integration
          {config.partner_app
            ? partnerBadge(config.partner_app)
            : statusBadge(config.credentials_status.astro_bridge || "not_configured")}
        </h3>
        <p className="mb-4 text-xs leading-relaxed text-ink-muted">
          How this client&apos;s own app talks to Anril. The <strong>shared secret</strong> is all a
          client needs to send WhatsApp templates and texts through Anril from their app; their
          developer reads the contract on the dashboard&apos;s <strong>Developer</strong> page, which
          shows whether a secret is on file but never its value. The URL and API key are only for
          expert hand-off (Anril pushing paid requests to their app), which also needs the
          <code className="rounded bg-surface-low px-1 py-0.5 text-[11px]">astro_bridge</code> flag
          under Business rules &gt; Custom Feature Flags. Ops-entered, not client self-service.
        </p>
        <div className="flex flex-col gap-5">
          {ASTRO_BRIDGE_FIELDS.map((field) => {
            const draft = astroBridgeDrafts[field.key];
            const saving = astroBridgeSaving === field.key;
            return (
              <div key={field.key} className="rounded-card border border-border bg-white p-4 shadow-sm">
                <div className="flex flex-col gap-3 md:flex-row md:items-end">
                  <label className="block min-w-0 flex-1">
                    <span className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-xs font-medium text-ink-muted">
                      <span className="flex items-center gap-1.5"><Link2 size={13} /> {field.label}</span>
                      {config.partner_app && (
                        <SavedLine
                          set={field.key === "astro_bridge_url" ? config.partner_app.url_set : config.partner_app.api_key_set}
                          savedAt={field.key === "astro_bridge_url" ? config.partner_app.url_saved_at : config.partner_app.api_key_saved_at}
                        />
                      )}
                    </span>
                    <input
                      type={field.secret ? "password" : "text"}
                      value={draft}
                      onChange={(e) => setAstroBridgeDrafts((prev) => ({ ...prev, [field.key]: e.target.value }))}
                      placeholder={field.secret ? "Enter a new value to set or replace" : "https://app.example.com"}
                      disabled={saving}
                      className="w-full rounded-xl border border-border bg-white px-3 py-2 text-sm text-ink outline-none transition-colors placeholder:text-ink-muted focus:border-primary disabled:opacity-60"
                    />
                    <span className="mt-1 block text-[11px] leading-relaxed text-ink-muted">{field.hint}</span>
                  </label>
                </div>
              </div>
            );
          })}
          <PartnerSecretBox
            tenantId={tenantId}
            set={config.partner_app?.secret_set ?? config.credentials_status.astro_bridge === "configured"}
            savedAt={config.partner_app?.secret_saved_at ?? null}
            onSaved={refreshConfig}
          />
        </div>
      </div>
    </div>
  );
}
