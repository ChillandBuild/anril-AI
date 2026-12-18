import { FileText, Image as ImageIcon, Video } from "lucide-react";
import type { SetupTemplate } from "@/lib/templateSetupApi";
import type { Draft } from "./setupDraft";

/** The message as the customer sees it: blanks filled with the example values. */
export function PhonePreview({ t, d }: { t: SetupTemplate; d: Draft }) {
  const type = t.header.locked ? t.header.type : d.headerType;
  const source = t.header.locked ? t.header.source : d.source;
  const customer = t.labels.findIndex((l) => /customer/i.test(l));
  const who = customer >= 0 && t.examples[customer] ? t.examples[customer] : "the customer";
  const fileNote =
    source === "anril" ? `made by Anril for ${who}` : source === "record" ? `${who}'s own file` : d.sampleName ?? "your uploaded file";
  const headerText = t.header.locked ? t.header.text : d.headerText;

  return (
    <div className="rounded-2xl bg-[#e9dfd3] p-3">
      <div className="max-w-[330px] whitespace-pre-line rounded-lg rounded-bl-sm bg-white px-2.5 py-2 text-[13px] leading-relaxed text-ink">
        {type === "TEXT" && headerText && <div className="mb-1 font-bold">{headerText}</div>}
        {type === "DOCUMENT" && (
          <div className="mb-2 flex items-center gap-2 whitespace-normal rounded-md bg-slate-100 p-2.5 text-xs">
            <FileText size={18} className="shrink-0 text-red-600" aria-hidden="true" />
            <div>
              <b>PDF</b>
              <div className="text-ink-muted">{fileNote}</div>
            </div>
          </div>
        )}
        {(type === "IMAGE" || type === "VIDEO") && (
          <div className="mb-2 flex h-28 flex-col items-center justify-center gap-1 whitespace-normal rounded-md bg-gradient-to-br from-primary-100 to-primary-50 px-2 text-center text-xs font-semibold text-primary-800">
            {type === "VIDEO" ? <Video size={18} aria-hidden="true" /> : <ImageIcon size={18} aria-hidden="true" />}
            {type === "VIDEO" ? "Video" : "Picture"}
            <span className="font-normal">{fileNote}</span>
          </div>
        )}
        <div>
          {d.pieces.map((p, i) =>
            p.kind === "text" ? <span key={i}>{p.text}</span> : <b key={i}>{t.examples[p.n - 1] ?? t.labels[p.n - 1] ?? `{{${p.n}}}`}</b>,
          )}
        </div>
        {d.footer && <div className="mt-1 text-xs text-ink-muted">{d.footer}</div>}
        <div className="text-right text-[11px] text-slate-400">10:02</div>
      </div>
      {t.buttons.length > 0 && (
        <div className="mt-1 flex max-w-[330px] flex-col gap-1">
          {t.buttons.map((b) => (
            <span key={b} className="rounded-lg bg-white py-1.5 text-center text-[12.5px] font-semibold text-sky-600">
              {b}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
