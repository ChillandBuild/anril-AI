"use client";
// "What would this cost?" from the reader's own numbers. An unknown price stays empty, never 0.
import { useState } from "react";
import { simulateCost } from "@/lib/memory-lab/cost";
import type { RegistryModel, RegistrySnapshot } from "@/lib/memory-lab/contract";
import { SIM_FIELDS, SIM_PRICES, fmtInr, fmtUsd, parseSim, type SimForm, type SimKey } from "@/lib/memory-lab/cost-view";
import { Facts, Note, SelectField, inputClass } from "../_ui/ui";

const price = (v: number | null | undefined) => (v === null || v === undefined ? "" : String(v));
const firstPriced = (models: RegistryModel[]) => (models.find((m) => m.pricing.inputUsdPer1m !== null) ?? models[0]).id;

function prices(registry: RegistrySnapshot, writerId: string, replyId: string) {
  const w = registry.writers.find((m) => m.id === writerId)?.pricing;
  const r = registry.replyModels.find((m) => m.id === replyId)?.pricing;
  return {
    writerInUsd: price(w?.inputUsdPer1m), writerOutUsd: price(w?.outputUsdPer1m),
    replyInUsd: price(r?.inputUsdPer1m), replyOutUsd: price(r?.outputUsdPer1m),
  };
}

export function Simulator({ registry }: { registry: RegistrySnapshot }) {
  const [writer, setWriter] = useState(() => firstPriced(registry.writers));
  const [reply, setReply] = useState(() => firstPriced(registry.replyModels));
  const [form, setForm] = useState<SimForm>(() => ({
    dailyUsers: "1000", messagesPerUser: "10", extractionPercent: "50", batchSize: "5",
    writerInputTokens: "900", writerOutputTokens: "120", replyInputTokens: "1600", replyOutputTokens: "90",
    embeddingsPerMessage: "1", embeddingTokens: "24",
    ...prices(registry, writer, reply), embeddingInUsd: "", usdToInr: String(registry.exchangeRate.usdToInr),
  }));
  const parsed = parseSim(form);
  const out = parsed.ok ? simulateCost(parsed.input) : null;

  const pick = (nextWriter: string, nextReply: string) => {
    setWriter(nextWriter);
    setReply(nextReply);
    // Only the changed model's prices reset, so a price typed for the other one survives.
    const next = prices(registry, nextWriter, nextReply);
    setForm((f) => ({
      ...f,
      ...(nextWriter !== writer ? { writerInUsd: next.writerInUsd, writerOutUsd: next.writerOutUsd } : {}),
      ...(nextReply !== reply ? { replyInUsd: next.replyInUsd, replyOutUsd: next.replyOutUsd } : {}),
    }));
  };

  const field = ([key, label]: readonly [SimKey, string]) => (
    <label key={key} className="flex min-w-0 flex-col gap-1 text-xs font-medium text-ink-secondary">
      {label}
      <input
        type="text" inputMode="decimal" value={form[key]} placeholder="Unknown"
        onChange={(e) => setForm((f) => ({ ...f, [key]: e.target.value }))}
        className={`${inputClass} w-full font-normal`}
      />
    </label>
  );
  const options = (models: RegistryModel[]) => models.map((m) => ({ value: m.id, label: m.label }));
  const money = (usd: number) => `${fmtUsd(usd)} (${fmtInr(usd * (parsed.ok ? parsed.input.usdToInr : 0))})`;

  return (
    <details className="rounded-card border border-border bg-white p-4 shadow-sm">
      <summary className="cursor-pointer text-base font-semibold text-ink">Cost simulator</summary>
      <div className="mt-3 space-y-4">
        <Note tone="warn" title="An estimate from your numbers, not a bill">
          The usage numbers start as examples. Model prices come from the registry copy ({registry.pricingVersion}) and none was checked with a provider.
        </Note>
        <div className="grid gap-3 sm:grid-cols-2">
          <SelectField label="Writer model" value={writer} onChange={(id) => pick(id, reply)} options={options(registry.writers)} />
          <SelectField label="Reply model" value={reply} onChange={(id) => pick(writer, id)} options={options(registry.replyModels)} />
        </div>
        <fieldset className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <legend className="mb-2 text-sm font-semibold text-ink">Usage</legend>
          {SIM_FIELDS.map(field)}
        </fieldset>
        <fieldset className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <legend className="mb-2 text-sm font-semibold text-ink">Prices (change any of them)</legend>
          {SIM_PRICES.map(field)}
        </fieldset>

        <div aria-live="polite">
          {!parsed.ok && (
            <Note tone="warn" title="No result yet">
              <ul className="list-disc pl-5">{parsed.errors.map((e) => <li key={e}>{e}</li>)}</ul>
            </Note>
          )}
          {out && (
            <Facts rows={[
              ["Messages a day", out.messages.toLocaleString("en-IN")],
              ["Writer calls a day", out.writerCalls.toLocaleString("en-IN")],
              ["Reply calls a day", out.replyCalls.toLocaleString("en-IN")],
              ["Embedding calls a day", out.embeddingCalls.toLocaleString("en-IN")],
              ["Writer, per day", money(out.writerUsd)],
              ["Reply, per day", money(out.replyUsd)],
              ["Embedding, per day", money(out.embeddingUsd)],
              ["Total per day", money(out.dayUsd)],
              ["Total per 30 days", money(out.monthUsd)],
              ["Per message", out.perMessageInr === null ? null : fmtInr(out.perMessageInr)],
            ]} />
          )}
        </div>
      </div>
    </details>
  );
}
