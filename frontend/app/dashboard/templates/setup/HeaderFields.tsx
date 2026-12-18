import { useRef, useState } from "react";
import { Loader2, Upload } from "lucide-react";
import { toast } from "sonner";
import { SAMPLE_LIMITS, uploadHeaderSample } from "@/lib/templateSetupApi";
import type { FileSource, SetupTemplate } from "@/lib/templateSetupApi";
import { HEADER_CHOICES, MEDIA_TYPES, SOURCE_LABELS } from "./setupDraft";
import type { Draft } from "./setupDraft";

const chipCls = (on: boolean) =>
  `cursor-pointer rounded-full border px-3 py-1 text-[12.5px] ${
    on ? "border-primary-600 bg-primary-50 font-semibold text-primary-800" : "border-[#e7e2da] bg-white text-ink"
  }`;

/** Header (top of the message), the file each customer gets, and the footer line. */
export function HeaderFields({ t, d, onChange, disabled }: { t: SetupTemplate; d: Draft; onChange: (p: Partial<Draft>) => void; disabled: boolean }) {
  const fileRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const noHeaders = !t.header.locked && !t.headers_allowed;
  const locked = t.header.locked || noHeaders;
  const media = MEDIA_TYPES.includes(d.headerType) ? (d.headerType as "IMAGE" | "DOCUMENT" | "VIDEO") : null;
  const sources = t.file_sources;

  function pickType(type: Draft["headerType"]) {
    const patch: Partial<Draft> = { headerType: type, sampleHandle: null, sampleName: null };
    if (MEDIA_TYPES.includes(type) && sources.length > 0 && !sources.includes(d.source)) patch.source = sources[0];
    onChange(patch);
  }

  async function onFile(file: File | undefined) {
    if (!file || !media) return;
    const lim = SAMPLE_LIMITS[media];
    if (file.size > lim.maxBytes) {
      toast.error(`That file is too big. ${lim.hint}.`);
      return;
    }
    setUploading(true);
    try {
      const out = await uploadHeaderSample(file);
      onChange({ sampleHandle: out.header_handle, sampleName: file.name });
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Couldn't upload that file. Try again.");
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  }

  const uploadBtn = (label: string) =>
    media && (
      <>
        <button
          type="button"
          disabled={disabled || uploading}
          onClick={() => fileRef.current?.click()}
          className="inline-flex h-8 items-center gap-1.5 rounded-full border border-primary-100 bg-primary-50 px-3 text-[12.5px] font-semibold text-primary-800 disabled:opacity-50"
        >
          {uploading ? <Loader2 size={13} className="animate-spin" /> : <Upload size={13} aria-hidden="true" />}
          {d.sampleName ? `${label}: ${d.sampleName}` : label}
        </button>
        <input ref={fileRef} type="file" accept={SAMPLE_LIMITS[media].accept} className="hidden" onChange={(e) => void onFile(e.target.files?.[0])} />
        <span className="ml-2 text-[11.5px] text-ink-muted">{SAMPLE_LIMITS[media].hint}</span>
      </>
    );

  return (
    <div className="mt-4 grid gap-3 border-t border-dashed border-[#e7e2da] pt-3 text-[12.5px]">
      <div className="grid gap-1 sm:grid-cols-[150px_minmax(0,1fr)] sm:gap-3">
        <span className="pt-1 font-semibold text-ink-muted">Top of the message (header)</span>
        {locked ? (
          <span className="pt-1 text-ink-muted">
            {noHeaders
              ? "None. This message can't carry a header yet."
              : <>{HEADER_CHOICES.find((c) => c.type === t.header.type)?.label ?? "None"}. This one can&apos;t be changed.</>}
          </span>
        ) : (
          <div className="grid gap-2">
            <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Header type">
              {HEADER_CHOICES.map((c) => (
                <label key={c.type} className={chipCls(d.headerType === c.type)}>
                  <input type="radio" className="hidden" name={`hdr-${t.key}`} checked={d.headerType === c.type} disabled={disabled} onChange={() => pickType(c.type)} />
                  {c.label}
                </label>
              ))}
            </div>
            {d.headerType === "TEXT" && (
              <input
                type="text"
                maxLength={60}
                value={d.headerText}
                disabled={disabled}
                onChange={(e) => onChange({ headerText: e.target.value })}
                placeholder="e.g. Order update (up to 60 letters)"
                className="h-8 w-full max-w-[340px] rounded-lg border border-[#e7e2da] bg-white px-2 text-[13px]"
              />
            )}
          </div>
        )}
      </div>

      {!locked && media && sources.length > 0 && (
        <div className="grid gap-1 sm:grid-cols-[150px_minmax(0,1fr)] sm:gap-3">
          <span className="pt-1 font-semibold text-ink-muted">Which file each customer gets</span>
          <div className="grid gap-2">
            <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Which file each customer gets">
              {sources.map((s: FileSource) => (
                <label key={s} className={chipCls(d.source === s)}>
                  <input type="radio" className="hidden" name={`src-${t.key}`} checked={d.source === s} disabled={disabled} onChange={() => onChange({ source: s })} />
                  {SOURCE_LABELS[s]}
                </label>
              ))}
            </div>
            <div className="text-[11.5px] leading-relaxed text-ink-muted">
              {d.source === "fixed" && <div>{uploadBtn("Upload the file")} <div className="mt-1">Example: your menu, price list or brochure. WhatsApp approves it with this same file.</div></div>}
              {d.source === "record" && (
                <div>
                  {uploadBtn("Upload a sample")}
                  <div className="mt-1">
                    Each customer&apos;s file comes from their own order, booking or lead. WhatsApp approves the message with this sample. A customer with no file does not get this message.
                  </div>
                </div>
              )}
              {d.source === "anril" && <div>Anril makes each customer&apos;s file when it sends. WhatsApp approves the layout once with a sample in your business&apos;s name.</div>}
            </div>
          </div>
        </div>
      )}

      <div className="grid gap-1 sm:grid-cols-[150px_minmax(0,1fr)] sm:gap-3">
        <span className="pt-1 font-semibold text-ink-muted">Bottom line (footer)</span>
        <div className="grid gap-1">
          <input
            type="text"
            maxLength={60}
            value={d.footer}
            disabled={disabled}
            onChange={(e) => onChange({ footer: e.target.value })}
            placeholder="Optional, e.g. your shop name and area (up to 60 letters)"
            className="h-8 w-full max-w-[340px] rounded-lg border border-[#e7e2da] bg-white px-2 text-[13px]"
          />
          <div className="text-[11.5px] text-ink-muted">Shown small and grey under the message. Same for every customer, so no blanks here.</div>
        </div>
      </div>
    </div>
  );
}
