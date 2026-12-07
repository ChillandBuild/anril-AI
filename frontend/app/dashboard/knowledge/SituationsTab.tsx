"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { AlertTriangle, ClipboardPaste, Copy, Plus } from "lucide-react";
import { api, type SituationList } from "@/lib/api";
import { useBusinessLines } from "@/components/BusinessLineSelect";
import KnowledgeGapAnswerForm from "./KnowledgeGapAnswerForm";
import { SITUATIONS_PROMPT } from "./kitContent";
import SituationCardForm from "./SituationCardForm";
import SituationCardRow from "./SituationCardRow";
import SituationHistoryModal from "./SituationHistoryModal";
import SituationPasteModal from "./SituationPasteModal";
import { usageText } from "./situationsParse";
import WaitingForAnswer from "./WaitingForAnswer";

export const SITUATIONS_LIMITS_LINE =
  "Each card: when up to 160 characters, do up to 800. All cards go into replies until they pass 2,500 characters; after that, the 3 that best match the customer's message.";

export const SITUATIONS_EMPTY =
  "No situations yet. Add one, paste many, or answer a question waiting above.";

export default function SituationsTab({ canManage, gapQuestion }: { canManage: boolean; gapQuestion: string }) {
  const biz = useBusinessLines();
  const [data, setData] = useState<SituationList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [pasting, setPasting] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [historyId, setHistoryId] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await api.situations.list());
      setError(null);
    } catch (e) {
      setError(e instanceof Error && e.message ? e.message : "Could not load your situations.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function copyPrompt() {
    try {
      await navigator.clipboard.writeText(SITUATIONS_PROMPT);
      toast.success("Copied. Paste it into ChatGPT, Gemini or Claude, then add your rulebook.");
    } catch {
      toast.error("Could not copy. Please try again.");
    }
  }

  const topBtn =
    "inline-flex min-h-9 items-center gap-1.5 rounded-xl border border-surface-mid bg-white px-3.5 font-label text-xs font-semibold text-on-surface shadow-sm hover:bg-surface-low transition-colors";

  return (
    <div className="space-y-6">
      {gapQuestion && (
        <KnowledgeGapAnswerForm
          key={gapQuestion}
          question={gapQuestion}
          canManage={canManage}
          onSaved={load}
        />
      )}

      <WaitingForAnswer canEdit={canManage} skipQuestion={gapQuestion} onSaved={() => void load()} />

      <section className="space-y-3" aria-label="Situations">
        <p className="font-body text-xs text-on-surface-muted">{SITUATIONS_LIMITS_LINE}</p>
        {data && (
          <p className="font-label text-xs font-bold text-on-surface" aria-live="polite">
            {usageText(data.total_chars, data.all_in)}
          </p>
        )}

        <div className="flex flex-wrap items-center gap-2">
          {canManage && (
            <>
              <button type="button" onClick={() => { setAdding(true); setEditingId(null); }} disabled={adding} className="btn-primary inline-flex min-h-9 items-center gap-1.5 disabled:opacity-50">
                <Plus size={14} /> Add situation
              </button>
              <button type="button" onClick={() => setPasting(true)} className={topBtn}>
                <ClipboardPaste size={13} /> Paste many
              </button>
            </>
          )}
          <button type="button" onClick={() => void copyPrompt()} className={topBtn}>
            <Copy size={13} /> Copy situations prompt
          </button>
        </div>

        {adding && (
          <SituationCardForm
            initial={{ when: "", do: "", business_line_id: null }}
            submitLabel="Add situation"
            showLines={biz.shown}
            lines={biz.lines}
            linesEnabled={biz.shown}
            onCancel={() => setAdding(false)}
            onSubmit={async (v) => {
              await api.situations.create({ when: v.when, do: v.do, business_line_id: v.business_line_id });
              toast.success("Situation added. Anril will use it from the next reply.");
              setAdding(false);
              await load();
            }}
          />
        )}

        {error && !data && (
          <div role="alert" className="flex items-center gap-2 rounded-xl border border-red-200 bg-red-50 p-3 font-body text-xs text-red-800">
            <AlertTriangle size={14} /> {error}
            <button type="button" onClick={() => void load()} className="ml-auto font-semibold underline">Try again</button>
          </div>
        )}

        {!data && !error && (
          <div className="space-y-3" aria-label="Loading situations">
            {[0, 1, 2].map((i) => (
              <div key={i} className="h-24 animate-pulse rounded-2xl bg-surface-low" />
            ))}
          </div>
        )}

        {data && data.cards.length === 0 && !adding && (
          <div className="rounded-2xl border border-dashed border-surface-mid bg-surface p-8 text-center font-body text-sm text-on-surface-muted">
            {SITUATIONS_EMPTY}
          </div>
        )}

        {data && data.cards.length > 0 && (
          <ul className="space-y-3">
            {data.cards.map((card) => (
              <SituationCardRow
                key={card.id}
                card={card}
                canManage={canManage}
                showLines={biz.shown}
                lines={biz.lines}
                linesEnabled={biz.shown}
                editing={editingId === card.id}
                onEdit={() => { setEditingId(card.id); setAdding(false); }}
                onCancelEdit={() => setEditingId(null)}
                onChanged={() => { setEditingId(null); void load(); }}
                onHistory={() => setHistoryId(card.id)}
              />
            ))}
          </ul>
        )}
      </section>

      {pasting && (
        <SituationPasteModal
          showLines={biz.shown}
          lines={biz.lines}
          linesEnabled={biz.shown}
          savedChars={data?.total_chars ?? 0}
          onClose={() => setPasting(false)}
          onSaved={() => void load()}
        />
      )}
      {historyId && (
        <SituationHistoryModal
          itemId={historyId}
          canRestore={canManage}
          onClose={() => setHistoryId(null)}
          onRestored={() => { setHistoryId(null); void load(); }}
        />
      )}
    </div>
  );
}
