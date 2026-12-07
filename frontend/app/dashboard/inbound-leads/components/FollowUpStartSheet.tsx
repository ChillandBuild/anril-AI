"use client";
import { useEffect, useState } from "react";
import { Loader2, X } from "lucide-react";
import { toast } from "sonner";
import { createGroupAvoidingNameClash, followUpHrefForGroup, savePickedPeopleAsGroup } from "@/lib/customersApi";
import { CheckTick } from "@/components/ui/controls";
import { defaultFollowUpName, followUpHrefWithStops } from "../followUpStops";

interface Props {
  leadIds: string[];
  onClose: () => void;
  /** Called with the Follow-ups link once the group is ready. */
  onContinue: (href: string) => void;
}

function Row({
  label, note, checked, locked, onChange,
}: { label: string; note?: string; checked: boolean; locked?: boolean; onChange?: (v: boolean) => void }) {
  return (
    <label className="flex items-start gap-3 py-2">
      <CheckTick checked={checked} disabled={locked} onChange={(v) => onChange?.(v)} aria-label={label} className="mt-0.5" />
      <span className="min-w-0">
        <span className="block text-sm font-semibold text-[#0A1528]">{label}</span>
        {note && <span className="block text-xs text-[#64748b]">{note}</span>}
      </span>
    </label>
  );
}

/** "Start a follow-up" on Inbound leads: name, who, when to stop. The messages are written next, in Follow-ups. */
export function FollowUpStartSheet({ leadIds, onClose, onContinue }: Props) {
  const [name, setName] = useState(() => defaultFollowUpName());
  const [booked, setBooked] = useState(true);
  const [lost, setLost] = useState(true);
  const [autoJoin, setAutoJoin] = useState(false);
  const [busy, setBusy] = useState(false);
  const count = leadIds.length;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, onClose]);

  async function carryOn() {
    if (busy) return;
    const finalName = name.trim() || defaultFollowUpName();
    setBusy(true);
    try {
      let group;
      if (autoJoin) {
        // Hot people fill this group by themselves (the rule is re-checked every run).
        group = await createGroupAvoidingNameClash(finalName, { segment: "A", source_filter: "inbound" });
        toast.success(`Made "${group.name}": new Hot leads join automatically`);
      } else {
        group = await savePickedPeopleAsGroup(leadIds, new Date(), finalName);
        toast.success(`Saved ${count} ${count === 1 ? "person" : "people"} as "${group.name}"`);
      }
      onContinue(followUpHrefWithStops(followUpHrefForGroup(group.id), { booked, lost }));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not save the group");
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-dialog flex items-end justify-center bg-[#0A1528]/45 sm:items-center sm:p-4" onMouseDown={onClose}>
      <div
        role="dialog" aria-label="Start a follow-up"
        className="flex max-h-[92dvh] w-full flex-col rounded-t-2xl bg-white shadow-xl sm:max-w-md sm:rounded-2xl"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-[#e2e8f0] px-4 py-3">
          <h2 className="text-base font-bold text-[#0A1528]">Start a follow-up</h2>
          <button type="button" onClick={onClose} aria-label="Close" className="rounded-lg p-1.5 text-[#64748b] hover:bg-[#f1f5f9]">
            <X size={16} />
          </button>
        </div>

        <div className="space-y-4 overflow-y-auto px-4 py-4">
          <div>
            <label htmlFor="followup-name" className="mb-1 block text-xs font-bold uppercase tracking-wide text-[#64748b]">Name</label>
            <input
              id="followup-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={80}
              className="h-10 w-full rounded-lg border border-[#e2e8f0] px-3 text-sm text-[#0A1528] outline-none focus:border-[#0A1528]"
            />
          </div>

          <div>
            <p className="mb-1 text-xs font-bold uppercase tracking-wide text-[#64748b]">Who</p>
            <p className="text-sm text-[#0A1528]">
              {autoJoin
                ? "All Hot leads, and new ones as they come"
                : `${count} ${count === 1 ? "person" : "people"} you picked`}
            </p>
          </div>

          <div>
            <p className="mb-1 text-xs font-bold uppercase tracking-wide text-[#64748b]">Stop when they&hellip;</p>
            <div className="divide-y divide-[#f1f5f9]">
              <Row label="Reply to any message" note="Always on: a reply restarts the clock" checked locked />
              <Row label="Get marked Booked or Came / Paid" checked={booked} onChange={setBooked} />
              <Row label="Get marked Lost" checked={lost} onChange={setLost} />
              <Row label="Say stop or not interested" note="Always on" checked locked />
            </div>
          </div>

          <div className="rounded-xl bg-[#f8fafc] px-3 py-1">
            <Row
              label="New Hot leads join automatically"
              note={autoJoin ? "Uses a Hot-leads group instead of the people you picked" : undefined}
              checked={autoJoin} onChange={setAutoJoin}
            />
          </div>
        </div>

        <div className="flex gap-2 border-t border-[#e2e8f0] px-4 py-3">
          <button type="button" onClick={onClose} disabled={busy}
            className="h-10 flex-1 rounded-lg border border-[#e2e8f0] text-sm font-semibold text-[#0A1528] hover:bg-[#f8fafc] disabled:opacity-50">
            Cancel
          </button>
          <button type="button" onClick={() => void carryOn()} disabled={busy}
            className="flex h-10 flex-[1.4] items-center justify-center gap-2 rounded-lg bg-[#0A1528] text-sm font-bold text-white hover:bg-[#13233f] disabled:opacity-60">
            {busy && <Loader2 size={14} className="animate-spin" />} Continue to messages
          </button>
        </div>
      </div>
    </div>
  );
}
