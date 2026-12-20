"use client";

import { useMemo, useState } from "react";

/** Catalogue items to tick, with a search box (Offers: sale and code items; Customers groups: bought items). */
export type ItemOption = { id: string; name: string };

export function ItemChecklist({ items, picked, onChange, disabled }: {
  items: ItemOption[]; picked: string[]; onChange: (ids: string[]) => void; disabled?: boolean;
}) {
  const [q, setQ] = useState("");
  const shown = useMemo(() => items.filter((i) => i.name.toLowerCase().includes(q.trim().toLowerCase())).slice(0, 200), [items, q]);
  return (
    <div className="rounded-lg border border-[#e2e8f0]">
      <input className="h-9 w-full rounded-t-lg border-b border-[#e2e8f0] px-3 text-sm focus:outline-none" placeholder="Search items"
        value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search items" />
      <div className="max-h-48 overflow-y-auto p-2">
        {shown.map((i) => (
          <label key={i.id} className="flex items-center gap-2 rounded px-1 py-1 text-sm text-ink hover:bg-surface-low">
            <input type="checkbox" checked={picked.includes(i.id)} disabled={disabled}
              onChange={(e) => onChange(e.target.checked ? [...picked, i.id] : picked.filter((x) => x !== i.id))} />
            {i.name}
          </label>
        ))}
        {!shown.length && <p className="px-1 py-2 text-sm text-ink-muted">No items match.</p>}
      </div>
      <p className="border-t border-[#e2e8f0] px-3 py-1.5 text-xs text-ink-muted">{picked.length} picked</p>
    </div>
  );
}
