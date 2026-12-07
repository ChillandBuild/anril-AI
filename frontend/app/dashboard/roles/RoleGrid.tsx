"use client";
import { Check, Minus } from "lucide-react";
import { cn } from "@/lib/utils";
import { costFootnote, gridColumns, gridFootnote, type GridRole, type GridRow } from "@/lib/roleGrid";

/** Read-only: what each role can do. No tapping to change anything; roles are edited in the cards above. */
export function RoleGrid({ roles, rows, costsOwnerOnly = false, viewerIsOwner = false }: {
  roles: GridRole[];
  rows: GridRow[];
  /** The owner's "Only I can see cost price and profit" switch, as saved. */
  costsOwnerOnly?: boolean;
  viewerIsOwner?: boolean;
}) {
  if (rows.length === 0) return null;
  const columns = gridColumns(roles, rows);
  const note = gridFootnote(roles);
  const costNote = costFootnote(costsOwnerOnly, viewerIsOwner);
  return (
    <section className="card mt-5 min-w-0 rounded-3xl p-4 sm:p-5" aria-label="What each role can do">
      <h2 className="font-display text-base font-black text-ink">What each role can do</h2>
      <div className="mt-3 overflow-x-auto">
        <table className="w-full min-w-max border-collapse text-left">
          <thead>
            <tr>
              <th className="py-2 pr-4"><span className="sr-only">What they can do</span></th>
              {columns.map((c) => (
                <th key={c.id} className="px-3 py-2 text-center font-label text-xs font-bold text-ink">{c.name}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.key} className="border-t border-border-subtle">
                <th scope="row" className="py-2.5 pr-4 font-body text-sm font-semibold text-ink">{row.label}</th>
                {columns.map((c) => (
                  <td key={c.id} className="px-3 py-2.5 text-center">
                    {c.can[row.key] ? (
                      <Check size={16} className="mx-auto text-emerald-600" aria-label="Can" />
                    ) : (
                      <Minus size={16} className="mx-auto text-ink-muted/50" aria-label="Cannot" />
                    )}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {note && <p className="mt-3 font-body text-xs text-ink-muted">{note}</p>}
      {costNote && <p className={cn("font-body text-xs text-ink-muted", note ? "mt-1" : "mt-3")}>{costNote}</p>}
    </section>
  );
}
