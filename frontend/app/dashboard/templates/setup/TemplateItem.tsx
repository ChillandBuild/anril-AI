import Link from "next/link";
import { ChevronDown } from "lucide-react";
import { OWN_PAGE_LINKS } from "@/lib/templateSetupApi";
import type { SetupTemplate } from "@/lib/templateSetupApi";
import { HeaderFields } from "./HeaderFields";
import { PhonePreview } from "./PhonePreview";
import { STATUS_TEXT, draftProblem, isSelectable } from "./setupDraft";
import type { Draft } from "./setupDraft";

const NL = " ⏎ ";

interface Props {
  t: SetupTemplate;
  d: Draft;
  open: boolean;
  focused: boolean;
  /** What WhatsApp or the backend said about the last send of this template. */
  sendProblem?: string;
  indented?: boolean;
  onToggleOpen: () => void;
  onChange: (patch: Partial<Draft>) => void;
  onReset: () => void;
}

const CATEGORY_LABEL: Record<string, string> = { MARKETING: "Marketing", UTILITY: "Utility", AUTHENTICATION: "Authentication" };

export function TemplateItem({ t, d, open, focused, sendProblem, indented, onToggleOpen, onChange, onReset }: Props) {
  const selectable = isSelectable(t);
  const st = STATUS_TEXT[t.status];
  const problem = draftProblem(t, d);
  const ownLink = t.own_page ? OWN_PAGE_LINKS[t.key] : undefined;
  const reason = t.picked
    ? `Using your template ${t.picked}`
    : t.needed
      ? "Needed for what you turned on"
      : "Optional";

  function setText(i: number, value: string) {
    onChange({ pieces: d.pieces.map((p, j) => (j === i && p.kind === "text" ? { kind: "text", text: value.split(NL).join("\n") } : p)) });
  }

  return (
    <div id={`tpl-${t.key}`} className={`border-t border-[#e7e2da] ${indented ? "ml-4 border-l pl-3" : ""} ${focused ? "rounded-xl bg-primary-50/40 ring-2 ring-primary-100" : ""}`}>
      <div className="flex items-center gap-2.5 py-2.5">
        {selectable ? (
          <input
            type="checkbox"
            checked={d.selected}
            onChange={(e) => onChange({ selected: e.target.checked })}
            aria-label={`Include ${t.title}`}
            className="h-[17px] w-[17px] accent-primary-700"
          />
        ) : (
          <span className="w-[17px] text-center text-emerald-600" aria-hidden="true">{t.status === "APPROVED" ? "✓" : "…"}</span>
        )}
        <button type="button" onClick={onToggleOpen} aria-expanded={open} className="flex min-w-0 flex-1 items-center gap-2 text-left">
          <span className="min-w-0 flex-1">
            <span className="flex flex-wrap items-center gap-1.5 text-sm font-semibold text-ink">
              {t.title}
              {t.new && <span className="rounded-full bg-orange-50 px-2 py-0.5 text-[11px] font-semibold text-orange-700">New</span>}
            </span>
            <span className="block truncate text-xs text-ink-muted">{reason} · {t.name}</span>
          </span>
          <span className="hidden rounded-full bg-indigo-50 px-2 py-0.5 text-[11.5px] font-semibold text-indigo-800 sm:inline">{CATEGORY_LABEL[t.category] ?? "Utility"}</span>
          <span className={`whitespace-nowrap rounded-full px-2 py-0.5 text-[11.5px] font-semibold ${st.cls}`}>{st.label}</span>
          <ChevronDown size={16} className={`shrink-0 text-ink-muted transition-transform ${open ? "" : "-rotate-90"}`} aria-hidden="true" />
        </button>
      </div>
      {sendProblem && <div role="alert" className="mb-2 ml-7 rounded-lg bg-red-50 px-3 py-2 text-[12.5px] text-red-700">{sendProblem}</div>}
      {open && (
        <div className="grid gap-4 pb-4 pl-7 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
          {t.rejection_reason && (t.status === "REJECTED" || t.status === "PAUSED" || t.status === "DISABLED") && (
            <div className="rounded-lg bg-red-50 px-3 py-2 text-[12.5px] text-red-700 lg:col-span-2">WhatsApp said: {t.rejection_reason}</div>
          )}
          <div className="min-w-0">
            {t.purpose && <p className="mb-2 text-[12.5px] text-ink-muted">{t.purpose}</p>}
            {t.own_page ? (
              <div className="rounded-lg border border-[#e7e2da] bg-[#fcfcfd] px-3 py-2.5 text-[13px] text-ink">
                Wording is set on its page.{" "}
                {ownLink && <Link href={ownLink} className="font-semibold text-primary-700 underline">Open it</Link>}
              </div>
            ) : t.fixed ? (
              <div className="rounded-lg border border-[#e7e2da] bg-[#fcfcfd] px-3 py-2.5 text-[13px] text-ink">
                WhatsApp writes this message; it can&apos;t be changed. The code and how long it lasts are filled in for each person.
              </div>
            ) : (
              <>
                <p className="mb-1.5 text-xs font-semibold text-ink-muted">
                  {t.words_locked
                    ? "This message tells people what is recorded before they agree, so its words can't be changed. Anril fills in the coloured blanks."
                    : "Wording: click any underlined words and type to change them. The coloured blanks are filled in by Anril for each customer, so they stay."}
                </p>
                <div className="rounded-lg border border-[#e7e2da] bg-[#fcfcfd] px-3 py-2 leading-[2.3]">
                  {d.pieces.map((p, i) =>
                    p.kind === "text" ? (
                      <input
                        key={i}
                        value={p.text.split("\n").join(NL)}
                        onChange={(e) => setText(i, e.target.value)}
                        aria-label="Fixed words"
                        readOnly={!selectable || t.words_locked}
                        style={{ width: `${Math.max(3, p.text.length + 2)}ch` }}
                        className="max-w-full border-0 border-b border-dashed border-slate-400 bg-transparent px-0.5 text-[13px] text-ink hover:bg-slate-100 focus:border-primary-600 focus:bg-primary-50 focus:outline-none"
                      />
                    ) : (
                      <span
                        key={i}
                        title="Anril fills this in. It can't be removed or moved."
                        className="inline-block cursor-not-allowed select-none rounded-md bg-primary-100 px-1.5 text-xs font-bold leading-[1.8] text-primary-800"
                      >
                        {t.labels[p.n - 1] ?? `Blank ${p.n}`}
                      </span>
                    ),
                  )}
                </div>
                {problem && <div role="alert" className="mt-1.5 text-xs text-red-700">{problem}</div>}
                <button type="button" onClick={onReset} className="mt-1.5 text-xs font-semibold text-primary-700">Undo my changes</button>
                <HeaderFields t={t} d={d} onChange={onChange} disabled={!selectable} />
                <div className="mt-2 text-xs text-ink-muted">
                  {t.status === "APPROVED"
                    ? "Approved. Nothing to send."
                    : t.status === "PENDING"
                      ? "WhatsApp is checking this one. It can be edited again once it answers."
                      : `Sent to WhatsApp as ${CATEGORY_LABEL[t.category] ?? "Utility"}.`}
                </div>
              </>
            )}
          </div>
          <div>
            <p className="mb-1.5 text-xs font-semibold text-ink-muted">What the customer sees</p>
            <PhonePreview t={t} d={d} />
          </div>
        </div>
      )}
    </div>
  );
}
