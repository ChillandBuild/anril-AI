"use client";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { api, type Lead } from "@/lib/api";

/** The customer's birthday (leads.birthday): feeds the journey start "It's their birthday".
 *  Also filled by a CSV column or an ad / WhatsApp form; a filled one is never overwritten by a form. */
export function BirthdayField({ lead, onLeadUpdate }: { lead: Lead; onLeadUpdate?: (updated: Lead) => void }) {
  const saved = lead.birthday ?? "";
  const [value, setValue] = useState(saved);
  const [busy, setBusy] = useState(false);
  useEffect(() => setValue(saved), [saved, lead.id]);

  async function save(next: string | null) {
    setBusy(true);
    try {
      const updated = await api.leads.update(lead.id, { birthday: next });
      onLeadUpdate?.({ ...lead, ...updated });
      setValue(next ?? "");
      toast.success(next ? "Birthday saved" : "Birthday cleared");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Could not save the birthday. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <input type="date" aria-label="Birthday" value={value} min="1900-01-01" max={new Date().toLocaleDateString("en-CA")} disabled={busy}
        onChange={(e) => setValue(e.target.value)}
        className="rounded-lg border border-surface-mid bg-white px-2 py-1 font-body text-xs text-on-surface" />
      {value !== saved && value ? (
        <button type="button" disabled={busy} onClick={() => void save(value)}
          className="font-label text-xs font-semibold text-primary hover:underline disabled:opacity-50">
          {busy ? "Saving…" : "Save"}
        </button>
      ) : null}
      {saved && value === saved ? (
        <button type="button" disabled={busy} onClick={() => void save(null)}
          className="font-label text-xs font-semibold text-on-surface-muted hover:underline disabled:opacity-50">
          Clear
        </button>
      ) : null}
    </div>
  );
}
