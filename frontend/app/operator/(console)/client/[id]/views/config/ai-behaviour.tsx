"use client";
import { Image as ImageIcon, Loader2, MessageCircle, Mic, ShoppingBag, Sparkles } from "lucide-react";
import { Select } from "@/components/ui/Select";
import { OperatorToggle } from "../../../../components/operator-toggle";
import { OWNER_WHATSAPP_MODES, REPLY_LANGUAGE_MODES, SHOP_ORDER_MODES, RETRIEVAL_MODES, VOICE_SPEAKERS, type ConfigData } from "./constants";
import type { ClientConfig } from "./useClientConfig";

export function AiBehaviourTab({ c, config }: { c: ClientConfig; config: ConfigData }) {
  const {
    autoReplySaving, updateAutoReply, updateAutoReplySource, voiceReplySaving, updateVoiceReplies, voiceSettingSaving, updateVoiceSetting,
    mediaRecommendationSaving, updateMediaRecommendationSetting, retrievalSaving, updateRetrievalMode, replyLanguageSaving, updateReplyLanguageMode,
    ownerWhatsappSaving, updateOwnerWhatsappMode, shopOrderSaving, updateShopOrderMode,
  } = c;
  const voiceSettings = {
    speaker: config.settings.ai_voice_reply_speaker ?? "Kore",
  };
  const mediaRecommendationsEnabled = config.settings.ai_media_recommendations_enabled ?? false;
  const mediaMaxImagesCeiling = Number(config.settings.catalog_ai_max_images_ceiling ?? 5);

  return (
    <div className="space-y-6">
      <p className="text-xs text-ink-muted">
        Usage counts for these AI features are on the <span className="font-medium text-ink-secondary">Entitlements &amp; Usage</span> tab.
      </p>

      {/* AI Auto-Reply */}
      <div>
        <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
          <Sparkles size={16} className="text-ink-muted" />
          AI Auto-Reply
        </h3>
        <div className="rounded-card border border-border bg-white p-4 shadow-sm">
          <p className="mb-3 text-xs leading-relaxed text-ink-muted">
            Same switches as the client&apos;s Settings &gt; Auto-Reply. A message goes out only when its master switch and its row are both on. Each switch saves at once.
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            {([
              ["ai_auto_reply_enabled", "AI Replies", "Every AI reply, photo/video reply, “typing…”, AI follow-up and nudge."],
              ["instant_templates_enabled", "Instant Templates", "The welcome template a new lead gets from a connected source, and partner API sends."],
            ] as const).map(([key, title, text]) => (
              <div key={key} className="flex items-start justify-between gap-3 rounded-lg border border-border-subtle bg-surface-subtle/60 p-3">
                <div className="min-w-0">
                  <p className="text-sm font-semibold text-ink">{title}</p>
                  <p className="mt-0.5 text-xs leading-relaxed text-ink-muted">{text}</p>
                </div>
                <OperatorToggle
                  checked={config.settings[key] !== false}
                  onChange={(next) => updateAutoReply(key, next)}
                  loading={autoReplySaving === key}
                  disabled={autoReplySaving !== null && autoReplySaving !== key}
                  aria-label={`${title} on or off`}
                />
              </div>
            ))}
          </div>

          {config.auto_reply_sources && config.auto_reply_sources.length > 0 && (
            <table className="mt-4 w-full border-collapse text-sm">
              <thead>
                <tr className="border-b border-border-subtle text-[10.5px] font-bold uppercase tracking-wider text-ink-muted">
                  <th className="py-2 pr-2 text-left">Source</th>
                  <th className="w-20 py-2 text-center leading-tight sm:w-32">Instant template</th>
                  <th className="w-20 py-2 text-center leading-tight sm:w-32">AI replies</th>
                </tr>
              </thead>
              <tbody>
                {config.auto_reply_sources.map((row) => (
                  <tr key={row.key} className="border-b border-border-subtle last:border-b-0">
                    <td className="py-2 pr-2">
                      <span className="font-medium text-ink">{row.label}</span>
                      {row.hint && <span className="block text-xs text-ink-muted">{row.hint}</span>}
                    </td>
                    {(["template", "ai"] as const).map((field) => {
                      const masterOn = config.settings[field === "ai" ? "ai_auto_reply_enabled" : "instant_templates_enabled"] !== false;
                      const value = row[field];
                      const savingKey = `${row.key}:${field}`;
                      return (
                        <td key={field} className="py-2 text-center">
                          <div className="flex justify-center">
                            {value === null ? (
                              <span className="text-xs text-ink-muted" aria-label="Not available">–</span>
                            ) : (
                              <OperatorToggle
                                size="sm"
                                checked={value}
                                onChange={(next) => updateAutoReplySource(row.key, field, next)}
                                loading={autoReplySaving === savingKey}
                                disabled={!masterOn || (autoReplySaving !== null && autoReplySaving !== savingKey)}
                                aria-label={`${row.label} ${field === "ai" ? "AI replies" : "instant template"}`}
                              />
                            )}
                          </div>
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      {/* AI Voice Replies */}
      <div>
        <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
          <Mic size={16} className="text-ink-muted" />
          AI Voice Replies
        </h3>
        <div className="rounded-card border border-border bg-white p-4 shadow-sm">
          <div className="flex items-start justify-between gap-4">
            <div className="min-w-0">
              <p className="text-sm font-semibold text-ink">Reply with WhatsApp audio</p>
              <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                When a customer sends a WhatsApp voice note, Anril transcribes it and replies back as a Gemini-generated voice note for this client.
              </p>
            </div>
            <OperatorToggle
              checked={config.settings.ai_voice_reply_enabled}
              onChange={updateVoiceReplies}
              loading={voiceReplySaving}
              disabled={!config.settings.ai_auto_reply_enabled}
              aria-label="Toggle AI voice replies"
            />
          </div>
          {!config.settings.ai_auto_reply_enabled && (
            <p className="mt-3 text-xs text-warning">Enable AI Auto-Reply before turning on voice replies.</p>
          )}
          <div className="mt-4 border-t border-border-subtle pt-4">
            <label className="block">
              <span className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-ink-muted">
                <Mic size={13} /> Voice
              </span>
              <Select
                value={voiceSettings.speaker}
                onChange={(v) => updateVoiceSetting("ai_voice_reply_speaker", v)}
                disabled={voiceSettingSaving === "ai_voice_reply_speaker"}
                options={VOICE_SPEAKERS.map((option) => ({ value: option.value, label: option.label }))}
              />
            </label>
          </div>
        </div>
      </div>

      {/* AI Media Recommendations */}
      <div>
        <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
          <ImageIcon size={16} className="text-ink-muted" />
          AI Media Recommendations
        </h3>
        <div className="rounded-card border border-border bg-white p-4 shadow-sm">
          <div className="flex items-start justify-between gap-4">
            <div className="min-w-0">
              <p className="text-sm font-semibold text-ink">Recommend catalog images</p>
              <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                Master switch for this client&apos;s catalog AI recommendations. When off, recommendations are hard-disabled regardless of what the client has chosen in their own catalog settings. The client controls whether it&apos;s on and how many images per reply within the ceiling below.
              </p>
            </div>
            <OperatorToggle
              checked={mediaRecommendationsEnabled}
              onChange={(checked) => updateMediaRecommendationSetting("ai_media_recommendations_enabled", checked)}
              loading={mediaRecommendationSaving === "ai_media_recommendations_enabled"}
              aria-label="Toggle AI media recommendations"
            />
          </div>
          <div className="mt-4 border-t border-border-subtle pt-4">
            <label className="block">
              <span className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-ink-muted">
                <ImageIcon size={13} /> Maximum images ceiling
              </span>
              <Select
                value={Number.isFinite(mediaMaxImagesCeiling) ? String(mediaMaxImagesCeiling) : "5"}
                onChange={(v) => updateMediaRecommendationSetting("catalog_ai_max_images_ceiling", v)}
                disabled={mediaRecommendationSaving === "catalog_ai_max_images_ceiling"}
                options={[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((count) => ({ value: String(count), label: String(count) }))}
              />
              <span className="mt-1 block text-[11px] text-ink-muted">The client can choose any value up to this; they can never exceed it.</span>
            </label>
          </div>
        </div>
      </div>

      {/* Knowledge Search Mode */}
      <div>
        <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
          <Sparkles size={16} className="text-ink-muted" />
          Knowledge Search Mode
        </h3>
        <div className="grid gap-4 md:grid-cols-3">
          {RETRIEVAL_MODES.map((option) => {
            const selected = config.settings.kb_retrieval_mode === option.id;
            const saving = retrievalSaving === option.id;
            return (
              <button
                key={option.id}
                type="button"
                onClick={() => updateRetrievalMode(option.id)}
                disabled={!!retrievalSaving || selected}
                className={`rounded-card border p-4 text-left shadow-sm transition-all ${
                  selected
                    ? "border-primary bg-primary-light text-ink ring-1 ring-primary/10"
                    : "border-border bg-white hover:border-primary-muted"
                } ${retrievalSaving && !saving ? "opacity-70" : ""} disabled:cursor-default`}
              >
                <div className="flex items-start gap-3">
                  <div className="min-w-0">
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
                  </div>
                </div>
              </button>
            );
          })}
        </div>
      </div>

      {/* The master prompt is platform-wide: it is shown and edited only at
          /operator/prompt-template, not repeated under every client. */}
      <div>
        <div className="rounded-card border border-border bg-surface-low p-4 shadow-sm">
          <p className="mb-2 text-xs font-semibold text-ink">
            Client&apos;s product description (read-only)
          </p>
          <pre className="whitespace-pre-wrap font-body text-xs leading-relaxed text-ink-muted">
            {config.business_description || "The client has not written a description yet."}
          </pre>
        </div>
      </div>

      {/* Anril in WhatsApp: the team's own assistant, on the business's own primary number */}
      <div>
        <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
          <MessageCircle size={16} className="text-ink-muted" />
          Anril in WhatsApp (owner&apos;s assistant)
        </h3>
        <p className="mb-4 text-xs leading-relaxed text-ink-muted">
          The owner, and staff whose role allows it, change stock, prices, orders and chats from their own WhatsApp by writing to the
          business&apos;s primary number. It needs a connected primary number. Only the Anril team sets this; the client can&apos;t.
        </p>
        <div className="grid gap-4 md:grid-cols-3">
          {OWNER_WHATSAPP_MODES.map((option) => {
            const selected = config.settings.owner_whatsapp_mode === option.id;
            const saving = ownerWhatsappSaving === option.id;
            return (
              <button
                key={option.id}
                type="button"
                onClick={() => updateOwnerWhatsappMode(option.id)}
                disabled={!!ownerWhatsappSaving || selected}
                className={`rounded-card border p-4 text-left shadow-sm transition-all ${
                  selected
                    ? "border-primary bg-primary-light text-ink ring-1 ring-primary/10"
                    : "border-border bg-white hover:border-primary-muted"
                } ${ownerWhatsappSaving && !saving ? "opacity-70" : ""} disabled:cursor-default`}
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
      </div>

      {/* How customers order from the client's Online shop */}
      <div>
        <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
          <ShoppingBag size={16} className="text-ink-muted" />
          How customers order (Online shop)
        </h3>
        <p className="mb-4 text-xs leading-relaxed text-ink-muted">
          Only the Anril team sets this. The client still turns its Online shop, pickup and accept-first on or off itself.
        </p>
        <div className="grid gap-4 md:grid-cols-2">
          {SHOP_ORDER_MODES.map((option) => {
            const selected = (config.settings.shop_order_mode ?? "web") === option.id;
            const saving = shopOrderSaving === option.id;
            return (
              <button
                key={option.id}
                type="button"
                onClick={() => updateShopOrderMode(option.id)}
                disabled={!!shopOrderSaving || selected}
                className={`rounded-card border p-4 text-left shadow-sm transition-all ${
                  selected
                    ? "border-primary bg-primary-light text-ink ring-1 ring-primary/10"
                    : "border-border bg-white hover:border-primary-muted"
                } ${shopOrderSaving && !saving ? "opacity-70" : ""} disabled:cursor-default`}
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
      </div>

      {/* Reply Language */}
      <div>
        <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
          <Sparkles size={16} className="text-ink-muted" />
          Reply Language
        </h3>
        <p className="mb-4 text-xs leading-relaxed text-ink-muted">
          Controls what language/script AI replies use. Change this if the client asks for a fixed reply language instead of matching each lead.
        </p>
        <div className="grid gap-4 md:grid-cols-2">
          {REPLY_LANGUAGE_MODES.map((option) => {
            const selected = config.settings.reply_language_mode === option.id;
            const saving = replyLanguageSaving === option.id;
            return (
              <button
                key={option.id}
                type="button"
                onClick={() => updateReplyLanguageMode(option.id)}
                disabled={!!replyLanguageSaving || selected}
                className={`rounded-card border p-4 text-left shadow-sm transition-all ${
                  selected
                    ? "border-primary bg-primary-light text-ink ring-1 ring-primary/10"
                    : "border-border bg-white hover:border-primary-muted"
                } ${replyLanguageSaving && !saving ? "opacity-70" : ""} disabled:cursor-default`}
              >
                <div className="flex items-start gap-3">
                  <div className="min-w-0">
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
                  </div>
                </div>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
