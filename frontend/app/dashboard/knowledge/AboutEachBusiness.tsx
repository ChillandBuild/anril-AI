"use client";

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Loader2 } from "lucide-react";
import { useBusinessLines, resetBusinessLines } from "@/components/BusinessLineSelect";
import { ABOUT_MAX, businessLinesApi, type BusinessLine } from "@/lib/businessLinesApi";

/** Description tab: what the AI should know about each business, one box per business.
 *  Shown only when "Businesses on this number" is on and there are at least 2 businesses. */
export default function AboutEachBusiness({ canEdit }: { canEdit: boolean }) {
  const { lines, shown } = useBusinessLines();
  if (!shown) return null;
  return (
    <div className="bg-surface rounded-2xl p-6 md:p-8 border border-surface-mid shadow-sm space-y-5">
      <div>
        <h2 className="font-display text-lg font-bold text-primary">About each business</h2>
        <p className="font-body text-xs text-on-surface-muted mt-1 leading-relaxed">
          Anril uses this only when it is talking to someone about that business. Put the facts for each one here
          (what you sell, prices, timings). The description above stays the same for everyone.
        </p>
      </div>
      {lines.map((line) => (
        <AboutBox key={line.id} line={line} canEdit={canEdit} />
      ))}
    </div>
  );
}

function AboutBox({ line, canEdit }: { line: BusinessLine; canEdit: boolean }) {
  const [saved, setSaved] = useState(line.about || "");
  const [text, setText] = useState(line.about || "");
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    setSaved(line.about || "");
    setText(line.about || "");
  }, [line.id, line.about]);

  const dirty = text !== saved;
  const over = text.length > ABOUT_MAX;

  async function save() {
    setSaving(true);
    try {
      const row = await businessLinesApi.update(line.id, { about: text });
      setSaved(row.about ?? text);
      resetBusinessLines();
      toast.success(`Saved what Anril knows about ${line.name}.`);
    } catch (e) {
      toast.error(e instanceof Error && e.message ? e.message : "Could not save. Try again.");
    } finally {
      setSaving(false);
    }
  }

  const id = `about-${line.id}`;
  return (
    <div className="space-y-2">
      <label htmlFor={id} className="font-label text-sm font-semibold text-on-surface">
        {line.name}
      </label>
      <textarea
        id={id}
        value={text}
        disabled={!canEdit || saving}
        onChange={(e) => setText(e.target.value)}
        rows={5}
        className="w-full rounded-xl border border-surface-mid bg-surface-low p-3 text-sm text-on-surface focus:outline-none focus:ring-2 focus:ring-primary/30 disabled:opacity-60"
        placeholder={`What should Anril know about ${line.name}?`}
      />
      <div className="flex items-center justify-between gap-3">
        <span className={over ? "text-xs font-semibold text-red-600" : "text-xs text-on-surface-muted"}>
          {text.length} / {ABOUT_MAX}
        </span>
        {canEdit && (
          <button
            type="button"
            onClick={() => void save()}
            disabled={!dirty || over || saving}
            className="btn-primary min-h-9 disabled:opacity-50 inline-flex items-center gap-2"
          >
            {saving && <Loader2 size={14} className="animate-spin" />} Save
          </button>
        )}
      </div>
    </div>
  );
}
