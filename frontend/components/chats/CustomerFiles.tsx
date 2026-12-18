"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { FileText, Image as ImageIcon, Loader2, Paperclip, Trash2, Video } from "lucide-react";
import { toast } from "sonner";
import { Select } from "@/components/ui/Select";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import {
  attachFile, CustomerFile, deleteFile, fileLink, fileTargets, FileTarget, listFiles,
} from "@/lib/customerFilesApi";

const ICON = { document: FileText, image: ImageIcon, video: Video };

function size(bytes: number) {
  return bytes >= 1024 * 1024 ? `${(bytes / (1024 * 1024)).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

/**
 * Customer panel: this customer's own files. A template set to "Each customer's own file" sends the one for
 * that order or booking (or one on the customer). Files are deleted a year after they are added.
 */
export function CustomerFiles({ leadId }: { leadId: string }) {
  const { role, permissions } = useAuthRole();
  const canEdit = role === "owner" || permissions.includes("leads.manage");
  const [files, setFiles] = useState<CustomerFile[] | null>(null);
  const [error, setError] = useState(false);
  const [targets, setTargets] = useState<{ deals: FileTarget[]; bookings: FileTarget[] }>({ deals: [], bookings: [] });
  const [forWhat, setForWhat] = useState("customer");
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  // The lead shown now: a slow answer for the previous customer must never fill in this one's files.
  const current = useRef(leadId);
  current.current = leadId;

  const load = useCallback(async () => {
    try {
      const [f, t] = await Promise.all([listFiles(leadId), fileTargets(leadId)]);
      if (current.current !== leadId) return;
      setFiles(f.files);
      setTargets(t);
      setError(false);
    } catch {
      if (current.current === leadId) setError(true);
    }
  }, [leadId]);

  useEffect(() => {
    setFiles(null);
    setError(false);
    setTargets({ deals: [], bookings: [] });
    setForWhat("customer");
    void load();
  }, [load]);

  const label = (f: CustomerFile) =>
    (f.deal_id && targets.deals.find((d) => d.id === f.deal_id)?.label)
    || (f.booking_id && targets.bookings.find((b) => b.id === f.booking_id)?.label)
    || "This customer";

  async function add(file: File | undefined) {
    if (!file) return;
    const [kind, id] = forWhat.split(":");
    setBusy(true);
    try {
      await attachFile(file, leadId, kind === "deal" ? { dealId: id } : kind === "booking" ? { bookingId: id } : {});
      toast.success("File added.");
      await load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Couldn't add that file.");
    } finally {
      setBusy(false);
      if (input.current) input.current.value = "";
    }
  }

  async function open(f: CustomerFile) {
    try {
      const { url } = await fileLink(f.id);
      window.open(url, "_blank", "noopener,noreferrer");
    } catch {
      toast.error("Couldn't open that file.");
    }
  }

  async function remove(f: CustomerFile) {
    if (!window.confirm(`Delete ${f.filename}? Messages that need it won't go until another file is added.`)) return;
    try {
      await deleteFile(f.id);
      setFiles((all) => (all ?? []).filter((x) => x.id !== f.id));
    } catch {
      toast.error("Couldn't delete that file.");
    }
  }

  const options = [
    { value: "customer", label: "This customer (not one order or booking)" },
    ...targets.deals.map((d) => ({ value: `deal:${d.id}`, label: d.label })),
    ...targets.bookings.map((b) => ({ value: `booking:${b.id}`, label: b.label })),
  ];

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-1.5">
        <span className="text-on-surface-muted"><Paperclip size={12} /></span>
        <p className="font-label text-[10px] font-semibold text-on-surface-muted uppercase tracking-wider">Files</p>
      </div>
      {files === null && !error && <p className="font-body text-xs text-on-surface-muted">Loading…</p>}
      {error && <p className="font-body text-xs text-red-500">Couldn&apos;t load files.</p>}
      {files?.length === 0 && (
        <p className="font-body text-xs text-on-surface-muted">
          No files yet. Add their invoice or ticket here; messages set to send each customer&apos;s own file use it.
        </p>
      )}
      {files && files.length > 0 && (
        <ul className="space-y-1.5">
          {files.map((f) => {
            const Icon = ICON[f.kind] ?? FileText;
            return (
              <li key={f.id} className="flex items-center gap-2 rounded-lg border border-surface-mid bg-white p-2">
                <Icon size={14} className="shrink-0 text-on-surface-muted" />
                <button type="button" onClick={() => open(f)} className="min-w-0 flex-1 text-left">
                  <p className="truncate font-label text-xs font-semibold text-on-surface hover:underline">{f.filename}</p>
                  <p className="truncate font-body text-[11px] text-on-surface-muted">{label(f)} · {size(f.size_bytes)}</p>
                </button>
                {canEdit && (
                  <button type="button" onClick={() => remove(f)} aria-label={`Delete ${f.filename}`}
                    className="shrink-0 rounded p-1 text-on-surface-muted hover:bg-surface-mid hover:text-red-600">
                    <Trash2 size={13} />
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {canEdit && !error && files !== null && (
        <div className="space-y-1.5">
          {options.length > 1 && (
            <Select size="sm" aria-label="File is for" value={forWhat} onChange={setForWhat} options={options} />
          )}
          <input ref={input} type="file" hidden accept="application/pdf,image/jpeg,image/png,video/mp4,video/3gpp"
            onChange={(e) => add(e.target.files?.[0])} />
          <button
            type="button"
            disabled={busy}
            onClick={() => input.current?.click()}
            className="w-full flex items-center justify-center gap-1.5 py-2 rounded-lg border border-surface-mid font-label text-xs font-semibold text-on-surface hover:bg-surface-mid transition-colors disabled:opacity-50"
          >
            {busy ? <Loader2 size={12} className="animate-spin" /> : <Paperclip size={12} />} Add a file
          </button>
          <p className="font-body text-[10px] text-on-surface-muted">PDF up to 50 MB, photo up to 5 MB, video up to 16 MB. Kept for a year.</p>
        </div>
      )}
    </div>
  );
}
