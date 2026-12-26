"use client";
// Two runs side by side. With fair = false both sides are shown for reading only: no deltas, no better or worse.
import { Check } from "lucide-react";
import { formatMetric } from "@/lib/memory-lab/metrics";
import { cellValue, delta, differentTotals, type Cell, type Row } from "@/lib/memory-lab/scorecard";
import type { Metric } from "@/lib/memory-lab/contract";
import { Badge } from "./ui";

const OF: Record<string, string> = {
  unsupported: "conversations", missing: "conversations", ownership: "conversations", stale: "conversations",
  stale_answer: "conversations", uncertainty: "conversations", procedural_safety: "conversations",
  stored: "records", refused: "records", failed: "records", leaks: "replies checked",
};

function show(unit: Metric["unit"], value: number) {
  return formatMetric({
    id: "", label: "", definition: "", source: "", provenance: "synthetic_demo", missingReason: null, failingCaseIds: [],
    unit, numerator: value, denominator: 1,
  });
}

function text(row: Row, value: number) {
  return row.per && row.unit === "count" ? value.toFixed(1) : show(row.unit, value);
}

function under(row: Row, c: Cell): string | null {
  if (c.denominator === null) return null;
  if (row.unit === "ratio") return `${c.numerator} of ${c.denominator}`;
  if (row.per && row.unit === "count") return `${c.denominator} rated`;
  if (row.per) return `${show(row.unit, c.numerator!)} ÷ ${c.denominator}`;
  return row.id in OF ? `of ${c.denominator} ${OF[row.id]}` : `over ${c.denominator}`;
}

// "Not recorded" = the file never kept it; "Not evaluated" = nothing checked it.
const RECORDED = /^(writer_calls|embedding_calls|cost|wait)/;
function missingTitle(row: Row, c: Cell): string {
  if (c.missingReason === "Mem0 does not record this") return c.missingReason;
  return RECORDED.test(row.id) ? "Not recorded" : "Not evaluated";
}

function CellView({ row, c, better }: { row: Row; c: Cell; better: boolean }) {
  const v = cellValue(row, c);
  if (v === null) {
    return <><span className="block text-ink-muted">{missingTitle(row, c)}</span>{c.missingReason !== missingTitle(row, c) && <span className="block text-xs text-ink-muted">{c.missingReason}</span>}</>;
  }
  return (
    <>
      <span className="flex flex-wrap items-center gap-1.5">
        <span className="font-semibold tabular-nums text-ink">{text(row, v)}</span>
        {better && <Badge tone="bg-emerald-50 text-emerald-800 ring-emerald-200" Icon={Check}>Better</Badge>}
      </span>
      <span className="block text-xs tabular-nums text-ink-muted">{under(row, c)}</span>
    </>
  );
}

function change(row: Row): string {
  const d = delta(row);
  if (!d) {
    const both = cellValue(row, row.a) !== null && cellValue(row, row.b) !== null;
    return both && differentTotals(row) ? "Judged on different totals" : "No difference shown";
  }
  if (Math.abs(d.diff) < 1e-12) return "Same";
  const sign = d.diff > 0 ? "+" : "−";
  const size = Math.abs(d.diff);
  return row.unit === "ratio" ? `${sign}${Math.round(size * 1000) / 10} points` : `${sign}${text(row, size)}`;
}

export function CompareTable({ rows, nameA, nameB, fair, caption }: { rows: Row[]; nameA: string; nameB: string; fair: boolean; caption: string }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[36rem] text-left text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="border-b border-border align-bottom text-xs text-ink-secondary">
            <th scope="col" className="py-2 pr-3 font-semibold">Measure</th>
            <th scope="col" className="px-3 py-2 font-semibold">A: {nameA}</th>
            <th scope="col" className="px-3 py-2 font-semibold">B: {nameB}</th>
            {fair && <th scope="col" className="px-3 py-2 font-semibold">B minus A</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const winner = fair ? delta(row)?.winner : null;
            return (
              <tr key={row.id} data-row={row.id} className="border-b border-border align-top last:border-0">
                <th scope="row" className="max-w-[16rem] py-2 pr-3 font-medium text-ink">
                  {row.label}
                  <span className="block text-xs font-normal text-ink-muted">{row.definition}</span>
                </th>
                <td className="px-3 py-2"><CellView row={row} c={row.a} better={winner === "a"} /></td>
                <td className="px-3 py-2"><CellView row={row} c={row.b} better={winner === "b"} /></td>
                {fair && <td className="px-3 py-2 tabular-nums text-ink-secondary">{change(row)}</td>}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
