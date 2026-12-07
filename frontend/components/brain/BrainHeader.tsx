"use client";

import { useEffect, useRef, useState } from "react";
import { Loader2, MoreHorizontal, RefreshCw, Undo2 } from "lucide-react";
import { toast } from "sonner";
import { SwitchPill } from "@/components/ui/controls";
import { setAiAgentOn } from "@/lib/firstSetupApi";
import { knowledgeWebApi, undoQuestion, type UndoPreview } from "@/lib/knowledgeWebApi";

const BTN = "inline-flex min-h-10 items-center gap-2 rounded-lg border border-border bg-white px-3 font-label text-xs font-bold text-ink hover:bg-surface-mid focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary disabled:opacity-50";

/**
 * Controls row of the Brain page (the page title lives in AppHeader): the AI on/off switch (same setting
 * as Settings > Auto-reply), Refresh, and a "..." menu with "Undo last change". Undo's preview is fetched
 * when the menu opens, so nothing pops in late.
 */
export function BrainHeader({ aiOn, canSwitch, canUndo, onChanged, onRefresh, refreshing }: {
  aiOn: boolean;
  canSwitch: boolean;
  canUndo: boolean;
  onChanged: () => void;
  onRefresh: () => void;
  refreshing: boolean;
}) {
  const [on, setOn] = useState(aiOn);
  const [switching, setSwitching] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [undo, setUndo] = useState<UndoPreview | null>(null);
  const [undoing, setUndoing] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => setOn(aiOn), [aiOn]);

  useEffect(() => {
    if (!menuOpen) return;
    let live = true;
    setUndo(null);
    knowledgeWebApi.undoPreview().then((p) => live && setUndo(p)).catch(() => live && setUndo({ available: false }));
    const close = (e: MouseEvent) => { if (!menuRef.current?.contains(e.target as Node)) setMenuOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setMenuOpen(false); };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => { live = false; document.removeEventListener("mousedown", close); document.removeEventListener("keydown", esc); };
  }, [menuOpen]);

  async function flip(next: boolean) {
    if (switching) return;
    setSwitching(true);
    setOn(next);
    try {
      await setAiAgentOn(next);
      toast.success(next ? "AI is on." : "AI is off. Customers will wait for your team.");
      onChanged();
    } catch (err) {
      setOn(!next);
      toast.error(err instanceof Error ? err.message : "Couldn't change the AI switch.");
    } finally {
      setSwitching(false);
    }
  }

  async function undoLast() {
    if (!undo || !undo.available || undoing) return;
    if (!confirm(undoQuestion(undo))) return;
    setUndoing(true);
    try {
      await knowledgeWebApi.undo(undo.version_id);
      toast.success("Put back the earlier version.");
      setMenuOpen(false);
      onChanged();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Couldn't undo the last change.");
    } finally {
      setUndoing(false);
    }
  }

  return (
    <div className="flex flex-wrap items-center justify-end gap-3">
      <label className="inline-flex min-h-10 items-center gap-2 font-label text-xs font-bold text-ink">
        AI {on ? "on" : "off"}
        <SwitchPill on={on} onChange={(next) => void flip(next)} disabled={!canSwitch} loading={switching} size="sm" aria-label="AI replies on or off" />
      </label>
      <button type="button" disabled={refreshing} onClick={onRefresh} className={BTN} aria-label="Refresh status">
        <RefreshCw size={13} aria-hidden className={refreshing ? "animate-spin" : ""} />
        <span className="hidden sm:inline">Refresh status</span>
      </button>
      {canUndo && (
        <div ref={menuRef} className="relative">
          <button type="button" onClick={() => setMenuOpen((o) => !o)} className={BTN} aria-label="More actions" aria-expanded={menuOpen}>
            <MoreHorizontal size={15} aria-hidden />
          </button>
          {menuOpen && (
            <div className="absolute right-0 z-30 mt-1 w-56 rounded-xl border border-border bg-white p-1 shadow-card">
              {undo === null ? (
                <p className="flex items-center gap-2 px-3 py-2 font-body text-xs text-ink-secondary"><Loader2 size={12} className="animate-spin" aria-hidden /> Checking…</p>
              ) : undo.available ? (
                <button type="button" onClick={() => void undoLast()} disabled={undoing} className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left font-label text-xs font-bold text-ink hover:bg-surface-mid disabled:opacity-50">
                  {undoing ? <Loader2 size={13} className="animate-spin" aria-hidden /> : <Undo2 size={13} aria-hidden />}
                  Undo last change
                </button>
              ) : (
                <p className="px-3 py-2 font-body text-xs text-ink-secondary">Nothing to undo yet.</p>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
