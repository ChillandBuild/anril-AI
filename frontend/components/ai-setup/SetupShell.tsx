"use client";
import Link from "next/link";
import { Loader2, MessageCircle, Undo2 } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import { knowledgeWebApi, undoQuestion, type UndoPreview } from "@/lib/knowledgeWebApi";

/** The frame the three Anril Setup pages share: who may look, and the Test chat button. */
export function useSetupAccess() {
  const { role, permissions, loading } = useAuthRole();
  const has = (p: string) => role === "owner" || permissions.includes(p);
  return { loading, canView: has("knowledge.view") || has("knowledge.manage"), canEdit: has("knowledge.manage"), has };
}

/** "Undo last change": shown only when the Knowledge Base has a change to put back, and only to people who can manage it. */
function UndoLastChange({ onUndone }: { onUndone?: () => void }) {
  const { role, permissions } = useAuthRole();
  const canUndo = role === "owner" || permissions.includes("knowledge.manage");
  const [undo, setUndo] = useState<UndoPreview>({ available: false });
  const [undoing, setUndoing] = useState(false);

  useEffect(() => {
    if (!canUndo) return;
    let live = true;
    knowledgeWebApi.undoPreview().then((p) => live && setUndo(p)).catch(() => live && setUndo({ available: false }));
    return () => {
      live = false;
    };
  }, [canUndo]);

  async function undoLast() {
    if (!undo.available || undoing) return;
    if (!confirm(undoQuestion(undo))) return;
    setUndoing(true);
    try {
      await knowledgeWebApi.undo(undo.version_id);
      toast.success("Put back the earlier version.");
      onUndone?.();
      knowledgeWebApi.undoPreview().then(setUndo).catch(() => setUndo({ available: false }));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Couldn't undo the last change.");
    } finally {
      setUndoing(false);
    }
  }

  if (!canUndo || !undo.available) return null;
  return (
    <button type="button" onClick={() => void undoLast()} disabled={undoing} className="btn-secondary min-h-9 disabled:opacity-50">
      {undoing ? <Loader2 size={14} className="animate-spin" aria-hidden /> : <Undo2 size={14} aria-hidden />}
      Undo last change
    </button>
  );
}

/**
 * The one header row every Anril Setup tab shares. The page title and subtitle live in the app header; the body starts with this
 * row: the page's own controls on the left, "Undo last change" (when there is one) and Test chat on the right.
 * `onUndone` lets the page reload what the undo changed.
 */
export function SetupShell({ toolbar, onUndone, children }: { toolbar?: ReactNode; onUndone?: () => void; children: ReactNode }) {
  return (
    <div className="w-full space-y-4 px-4 py-4 sm:px-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">{toolbar}</div>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <UndoLastChange onUndone={onUndone} />
          <Link href="/dashboard/brain?section=test" className="btn-secondary min-h-9">
            <MessageCircle size={14} aria-hidden /> Test chat
          </Link>
        </div>
      </div>
      {children}
    </div>
  );
}

export function NoAccess() {
  return (
    <div className="py-20 text-center">
      <p className="font-body text-sm text-ink-secondary">You do not have access to this page.</p>
    </div>
  );
}
