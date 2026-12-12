"use client";
import { Fragment, useEffect, useState } from "react";
import { DollarSign, Check } from "lucide-react";
import { operatorFetch } from "@/lib/operator";
import { formatDate } from "@/lib/utils";
import { PROVIDER_LABELS } from "./format";

/** The price from an IST day on, e.g. Gemini 3.8 Flash from 2027-01-01. Usage before it keeps the earlier price. */
interface RateChange {
  effective_from: string;
  input_rate_per_1k_inr: number;
  output_rate_per_1k_inr: number;
}

interface ConfiguredRate {
  provider: string;
  model: string;
  input_rate_per_1k_inr: number;
  output_rate_per_1k_inr: number;
  updated_at: string;
  /** Only ever used for embeddings: no output tokens, so no output rate. */
  embedding?: boolean;
  /** Earliest first. Missing from a backend older than migration 396. */
  changes?: RateChange[];
}

interface MissingRate {
  provider: string;
  model: string;
  embedding?: boolean;
}

interface RatesData {
  configured: ConfiguredRate[];
  missing: MissingRate[];
}

function RateRow({
  provider, model, embedding = false, initialInput, initialOutput, onSaved, from, until, onAddChange, onCancel,
}: {
  provider: string;
  model: string;
  embedding?: boolean;
  initialInput: number | "";
  initialOutput: number | "";
  onSaved: () => void;
  /** Set = this row is a dated price change; "" = a new one whose day is still to be picked. */
  from?: string;
  /** The day the next price starts, shown under the first price. */
  until?: string;
  onAddChange?: () => void;
  onCancel?: () => void;
}) {
  const isChange = from !== undefined;
  const [day, setDay] = useState(from ?? "");
  const [inputRate, setInputRate] = useState<number | "">(initialInput);
  const [outputRate, setOutputRate] = useState<number | "">(initialOutput);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    setSaving(true);
    setError(null);
    setSaved(false);
    try {
      await operatorFetch("/api/v1/operator/provider-rates", {
        method: "PUT",
        body: JSON.stringify({
          provider, model,
          input_rate_per_1k_inr: Number(inputRate) || 0,
          output_rate_per_1k_inr: embedding ? 0 : Number(outputRate) || 0,
          ...(isChange ? { effective_from: day } : {}),
        }),
      });
      setSaved(true);
      onSaved();
      setTimeout(() => setSaved(false), 2000);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Save failed");
    } finally {
      setSaving(false);
    }
  }

  return (
    <tr className="border-t border-border-subtle">
      <td className="py-2 pr-3 text-xs text-ink">
        {!isChange && <span className="font-mono font-semibold">{model}</span>}
        {!isChange && until && <span className="block text-[11px] text-ink-muted">before {formatDate(until)}</span>}
        {from && <span className="whitespace-nowrap pl-3 text-[11px] text-ink-secondary">from {formatDate(from)}</span>}
        {from === "" && (
          <label className="flex items-center gap-1.5 pl-3 text-[11px] text-ink-secondary">
            from
            <input
              type="date"
              value={day}
              onChange={e => setDay(e.target.value)}
              aria-label={`First day of the new price for ${model}`}
              className="rounded-md border border-border px-2 py-1 text-xs focus:border-primary focus:outline-none"
            />
          </label>
        )}
        {onAddChange && (
          <button type="button" onClick={onAddChange} className="mt-0.5 block whitespace-nowrap text-left text-[11px] font-semibold text-primary">
            Add price change
          </button>
        )}
      </td>
      <td className="py-2 pr-3">
        {!isChange && (
          <span className="rounded-md bg-surface-mid px-1.5 py-0.5 text-[10px] font-semibold text-ink-secondary">
            {PROVIDER_LABELS[provider] || provider}
          </span>
        )}
      </td>
      <td className="py-2 pr-2">
        <input
          type="number"
          min={0}
          step="0.01"
          value={inputRate}
          onChange={e => setInputRate(e.target.value === "" ? "" : Number(e.target.value))}
          placeholder="0.00"
          aria-label={`Input rate for ${model}${from ? ` from ${formatDate(from)}` : ""}`}
          className="w-24 rounded-md border border-border px-2 py-1 text-xs font-mono focus:border-primary focus:outline-none"
        />
      </td>
      <td className="py-2 pr-3">
        {embedding ? (
          <span className="text-[11px] text-ink-muted" title="Embedding models are billed on input only">— input only</span>
        ) : (
        <input
          type="number"
          min={0}
          step="0.01"
          value={outputRate}
          onChange={e => setOutputRate(e.target.value === "" ? "" : Number(e.target.value))}
          placeholder="0.00"
          aria-label={`Output rate for ${model}${from ? ` from ${formatDate(from)}` : ""}`}
          className="w-24 rounded-md border border-border px-2 py-1 text-xs font-mono focus:border-primary focus:outline-none"
        />
        )}
      </td>
      <td className="py-2 text-right">
        {onCancel && (
          <button type="button" onClick={onCancel} className="mr-2 text-[11px] font-semibold text-ink-secondary">Cancel</button>
        )}
        <button
          onClick={save}
          disabled={saving || (isChange && !day) || inputRate === "" || (!embedding && outputRate === "")}
          className="inline-flex items-center gap-1 rounded-md bg-primary px-2.5 py-1 text-[11px] font-semibold text-white disabled:opacity-40"
        >
          {saved ? <Check size={12} /> : null}
          {saving ? "Saving…" : saved ? "Saved" : "Save"}
        </button>
        {error && <p className="mt-1 text-[10px] text-danger">{error}</p>}
      </td>
    </tr>
  );
}

export function RateManagementPanel({ onSaved }: { onSaved: () => void }) {
  const [data, setData] = useState<RatesData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [adding, setAdding] = useState<string | null>(null);   // "gemini:gemini-3.8-flash" while its new price is typed

  function load() {
    setLoading(true);
    operatorFetch<{ data: RatesData }>("/api/v1/operator/provider-rates")
      .then(res => setData(res.data))
      .catch(e => setError(e instanceof Error ? e.message : "Failed to load"))
      .finally(() => setLoading(false));
  }

  useEffect(() => { load(); }, []);

  function handleSaved() {
    setAdding(null);
    load();
    onSaved();
  }

  return (
    <div className="rounded-card border border-border bg-white p-5 shadow-sm">
      <div className="mb-1 flex items-center gap-2">
        <DollarSign size={15} className="text-ink-muted" />
        <p className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Cost rates</p>
      </div>
      <p className="mb-3 text-xs text-ink-muted">
        Rates you set here — pulled from your own real bills with each provider, not a public price list — drive every estimated-cost figure above.
        When a provider changes its price, add a price change with its first day: earlier usage keeps the old price.
      </p>

      {error && <p className="rounded-lg bg-red-50 p-3 text-xs text-danger">{error}</p>}
      {!error && loading && <p className="py-4 text-center text-sm text-ink-muted">Loading…</p>}

      {!error && !loading && data && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-left text-[10px] font-bold uppercase tracking-wide text-ink-muted">
                <th className="pb-1.5 pr-3">Model</th>
                <th className="pb-1.5 pr-3">Provider</th>
                <th className="pb-1.5 pr-2">₹ / 1K input</th>
                <th className="pb-1.5 pr-3">₹ / 1K output</th>
                <th className="pb-1.5"></th>
              </tr>
            </thead>
            <tbody>
              {data.missing.map(m => (
                <RateRow key={`${m.provider}:${m.model}`} provider={m.provider} model={m.model} embedding={m.embedding} initialInput="" initialOutput="" onSaved={handleSaved} />
              ))}
              {data.configured.map(c => {
                const id = `${c.provider}:${c.model}`;
                const changes = c.changes ?? [];
                const row = { provider: c.provider, model: c.model, embedding: c.embedding, onSaved: handleSaved };
                return (
                  <Fragment key={id}>
                    <RateRow
                      {...row}
                      initialInput={c.input_rate_per_1k_inr}
                      initialOutput={c.output_rate_per_1k_inr}
                      until={changes[0]?.effective_from}
                      onAddChange={adding === id ? undefined : () => setAdding(id)}
                    />
                    {changes.map(ch => (
                      <RateRow
                        key={ch.effective_from}
                        {...row}
                        from={ch.effective_from}
                        initialInput={ch.input_rate_per_1k_inr}
                        initialOutput={ch.output_rate_per_1k_inr}
                      />
                    ))}
                    {adding === id && (
                      <RateRow {...row} from="" initialInput="" initialOutput="" onCancel={() => setAdding(null)} />
                    )}
                  </Fragment>
                );
              })}
              {data.missing.length === 0 && data.configured.length === 0 && (
                <tr><td colSpan={5} className="py-4 text-center text-sm text-ink-muted">No models recorded yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
