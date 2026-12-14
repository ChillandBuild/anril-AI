"use client";
import { Clock, Loader2, Plus, Puzzle, X } from "lucide-react";
import { IDLE_CLOSE_DAYS_DEFAULT, IDLE_CLOSE_DAYS_MAX, IDLE_CLOSE_DAYS_MIN, MANAGED_FEATURE_KEYS, type ConfigData } from "./constants";
import type { ClientConfig } from "./useClientConfig";

export function BusinessRulesTab({ c, config }: { c: ClientConfig; config: ConfigData }) {
  const {
    idleCloseDraft, setIdleCloseDraft, idleCloseSaving, enabledFeatures,
    newFeatureKey, setNewFeatureKey, featureSaving, addCustomFeature, removeCustomFeature,
  } = c;
  const idleCloseValue = idleCloseDraft ?? String(config.settings.deal_idle_close_days ?? IDLE_CLOSE_DAYS_DEFAULT);
  const customFeatureKeys = enabledFeatures.filter(f => !MANAGED_FEATURE_KEYS.has(f));

  return (
    <div className="space-y-6">
      {/* Deal idle-close window */}
      <div>
        <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
          <Clock size={16} className="text-ink-muted" />
          Unpaid Deals
        </h3>
        <div className="flex items-end gap-3 rounded-card border border-border bg-white p-4 shadow-sm">
          <label className="block min-w-0 flex-1">
            <span className="mb-1.5 block text-xs font-medium text-ink-muted">Close unpaid deals after (days idle)</span>
            <input
              type="number"
              inputMode="numeric"
              min={IDLE_CLOSE_DAYS_MIN}
              max={IDLE_CLOSE_DAYS_MAX}
              step={1}
              value={idleCloseValue}
              onChange={(e) => setIdleCloseDraft(e.target.value)}
              disabled={idleCloseSaving}
              className="w-full rounded-xl border border-border bg-white px-3 py-2 text-sm text-ink outline-none transition-colors focus:border-primary disabled:opacity-60"
            />
            <span className="mt-1 block text-[11px] leading-relaxed text-ink-muted">
              2–90 days. A lead message or real progress resets the clock.
            </span>
          </label>
        </div>
      </div>

      {/* Custom Feature Flags */}
      <div>
        <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
          <Puzzle size={16} className="text-ink-muted" />
          Custom Feature Flags
        </h3>
        <p className="mb-4 text-xs leading-relaxed text-ink-muted">
          Raw flags with no plan/catalog entry of their own — for a one-off integration built
          for a specific client, like a paid-request hand-off to the client&apos;s own expert
          platform (<code className="rounded bg-surface-low px-1 py-0.5 text-[11px]">astro_bridge</code>).
          If another client needs a similar custom connection, enable a flag here and the
          matching setup fields appear for them under Settings → Connect Channels.
        </p>
        <div className="rounded-card border border-border bg-white p-4 shadow-sm">
          <div className="flex flex-wrap gap-2 mb-4">
            {customFeatureKeys.length === 0 && (
              <p className="text-xs text-ink-muted">No custom flags enabled for this client.</p>
            )}
            {customFeatureKeys.map((key) => (
              <span
                key={key}
                className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-low px-3 py-1 text-xs font-medium text-ink"
              >
                {key}
                <button
                  type="button"
                  onClick={() => removeCustomFeature(key)}
                  disabled={featureSaving}
                  aria-label={`Disable ${key}`}
                  className="text-ink-muted transition-colors hover:text-danger disabled:opacity-50"
                >
                  <X size={12} />
                </button>
              </span>
            ))}
          </div>
          <div className="flex gap-2">
            <input
              type="text"
              value={newFeatureKey}
              onChange={(e) => setNewFeatureKey(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") addCustomFeature(); }}
              placeholder="e.g. astro_bridge"
              disabled={featureSaving}
              className="flex-1 rounded-xl border border-border bg-white px-3 py-2 text-sm text-ink outline-none transition-colors placeholder:text-ink-muted focus:border-primary disabled:opacity-60"
            />
            <button
              type="button"
              onClick={addCustomFeature}
              disabled={featureSaving || !newFeatureKey.trim()}
              className="inline-flex h-10 items-center justify-center gap-1.5 rounded-xl bg-primary px-4 text-sm font-semibold text-white transition-colors hover:bg-primary/90 disabled:cursor-not-allowed disabled:bg-surface-mid disabled:text-ink-muted"
            >
              {featureSaving ? <Loader2 size={16} className="animate-spin" /> : <Plus size={16} />}
              Enable
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
