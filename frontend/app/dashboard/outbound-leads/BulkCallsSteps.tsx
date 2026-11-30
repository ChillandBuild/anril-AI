"use client";
import { useRef, type ReactNode } from "react";
import { FileSpreadsheet, Loader2, Phone, RefreshCw, Users } from "lucide-react";
import { Select } from "@/components/ui/Select";
import { cn } from "@/lib/utils";
import type { CustomerGroup } from "@/lib/api";
import type { VoiceAudio, VoicePreview } from "@/lib/voiceCampaigns";

const primaryBtn = "inline-flex items-center gap-2 rounded-xl bg-primary px-6 py-2.5 font-label text-sm font-semibold text-white shadow-sm transition-colors hover:bg-primary/90 disabled:cursor-not-allowed disabled:opacity-50";
const backBtn = "rounded-xl px-4 py-2.5 font-label text-sm text-on-surface-muted transition-colors hover:bg-surface-low";

export function StepCard({ step, title, children }: { step: number; title: string; children: ReactNode }) {
  return (
    <div className="rounded-2xl border border-gray-100 bg-white p-4 shadow-sm md:p-6">
      <p className="font-label text-xs font-semibold text-gray-500">Step {step} of 3</p>
      <h2 className="mt-1 font-headline text-lg font-bold text-on-surface">{title}</h2>
      <div className="mt-4">{children}</div>
    </div>
  );
}

function plural(n: number, one: string, many: string): string {
  return n === 1 ? one : many;
}

export type AudienceSource = "group" | "file";

export function StepAudience(p: {
  groups: CustomerGroup[] | null;
  groupsError: string | null;
  source: AudienceSource;
  onSource: (s: AudienceSource) => void;
  groupId: string;
  onGroup: (id: string) => void;
  fileName: string | null;
  onFile: (f: File) => void;
  fileError: string | null;
  preview: VoicePreview | null;
  previewLoading: boolean;
  previewError: string | null;
  onNext: () => void;
}) {
  const fileRef = useRef<HTMLInputElement>(null);
  const choices: { value: AudienceSource; label: string; icon: ReactNode }[] = [
    { value: "group", label: "Saved group", icon: <Users size={16} /> },
    { value: "file", label: "Upload a file", icon: <FileSpreadsheet size={16} /> },
  ];
  const pv = p.preview;
  const ready = !!pv && pv.total > 0 && !p.previewLoading;

  return (
    <StepCard step={1} title="Who should get this call?">
      <div className="grid gap-3 sm:grid-cols-2">
        {choices.map((c) => (
          <button
            key={c.value}
            type="button"
            onClick={() => p.onSource(c.value)}
            className={cn(
              "flex items-center gap-2 rounded-xl border px-4 py-3 text-left font-label text-sm font-semibold transition-colors",
              p.source === c.value ? "border-primary bg-primary-50 text-primary-700" : "border-gray-200 text-on-surface hover:bg-surface-low",
            )}
          >
            {c.icon} {c.label}
          </button>
        ))}
      </div>

      <div className="mt-4">
        {p.source === "group" ? (
          p.groups === null ? (
            <p className="flex items-center gap-2 font-body text-sm text-gray-500"><Loader2 size={14} className="animate-spin" /> Loading your groups…</p>
          ) : p.groups.length === 0 ? (
            <p className="font-body text-sm text-gray-500">{p.groupsError ?? "You have no saved groups yet. Upload a file instead."}</p>
          ) : (
            <Select
              aria-label="Saved group"
              value={p.groupId}
              onChange={p.onGroup}
              placeholder="Pick a group"
              options={p.groups.map((g) => ({ value: g.id, label: `${g.name} (${g.member_count})`, text: g.name }))}
            />
          )
        ) : (
          <div>
            <input
              ref={fileRef}
              type="file"
              accept=".csv,text/csv"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                e.target.value = "";
                if (f) p.onFile(f);
              }}
            />
            <button type="button" onClick={() => fileRef.current?.click()} className="inline-flex items-center gap-2 rounded-xl border border-gray-200 px-4 py-2.5 font-label text-sm font-semibold text-on-surface hover:bg-surface-low">
              <FileSpreadsheet size={14} /> {p.fileName ? "Choose a different file" : "Choose a CSV file"}
            </button>
            {p.fileName && <p className="mt-2 font-body text-sm text-gray-600">{p.fileName}</p>}
            <p className="mt-2 font-body text-xs text-gray-500">One column named phone. A column named name is optional.</p>
            {p.fileError && <p className="mt-2 font-body text-sm text-red-600">{p.fileError}</p>}
          </div>
        )}
      </div>

      <div className="mt-4 space-y-1 font-body text-sm text-gray-700" aria-live="polite">
        {p.previewLoading && <p className="flex items-center gap-2 text-gray-500"><Loader2 size={14} className="animate-spin" /> Checking the list…</p>}
        {p.previewError && <p className="text-red-600">{p.previewError}</p>}
        {pv && !p.previewLoading && (
          <>
            <p className="font-medium text-on-surface">{pv.total} {plural(pv.total, "person", "people")} will be called.</p>
            {pv.skipped_do_not_call > 0 && (
              <p>{pv.skipped_do_not_call} {plural(pv.skipped_do_not_call, "person who asked", "people who asked")} not to be called {plural(pv.skipped_do_not_call, "is", "are")} skipped automatically.</p>
            )}
            {pv.skipped_invalid > 0 && (
              <p>{pv.skipped_invalid} {plural(pv.skipped_invalid, "number is", "numbers are")} not valid and will be skipped.</p>
            )}
            {pv.total === 0 && <p className="text-amber-700">No one in this list can be called.</p>}
          </>
        )}
      </div>

      <div className="mt-5 flex justify-end">
        <button type="button" onClick={p.onNext} disabled={!ready} className={primaryBtn}>Next</button>
      </div>
    </StepCard>
  );
}

export function StepRecording(p: {
  audio: VoiceAudio | null;
  uploading: boolean;
  error: string | null;
  onPick: (f: File) => void;
  name: string;
  onName: (v: string) => void;
  callerId: string | null;
  onBack: () => void;
  onNext: () => void;
}) {
  const fileRef = useRef<HTMLInputElement>(null);
  const ready = !!p.audio && p.name.trim().length > 0 && !p.uploading;

  return (
    <StepCard step={2} title="What should they hear?">
      <input
        ref={fileRef}
        type="file"
        accept=".wav,.mp3,audio/wav,audio/x-wav,audio/mpeg"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          e.target.value = "";
          if (f) p.onPick(f);
        }}
      />
      {p.audio ? (
        <div className="rounded-xl bg-surface-low p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="min-w-0 truncate font-body text-sm font-medium text-on-surface">
              {p.audio.file_name}
              {p.audio.audio_seconds != null && <span className="font-normal text-gray-500"> · {Math.round(p.audio.audio_seconds)} seconds</span>}
            </p>
            <button type="button" onClick={() => fileRef.current?.click()} disabled={p.uploading} className="inline-flex items-center gap-1.5 font-label text-sm font-semibold text-primary hover:underline disabled:opacity-50">
              {p.uploading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />} Replace
            </button>
          </div>
          <audio controls src={p.audio.audio_url} className="mt-3 w-full" />
        </div>
      ) : (
        <button type="button" onClick={() => fileRef.current?.click()} disabled={p.uploading} className="inline-flex items-center gap-2 rounded-xl border border-dashed border-gray-300 px-5 py-4 font-label text-sm font-semibold text-on-surface hover:bg-surface-low disabled:opacity-50">
          {p.uploading ? <Loader2 size={14} className="animate-spin" /> : <Phone size={14} />}
          {p.uploading ? "Uploading…" : "Upload your recording (.wav or .mp3, up to 5 MB)"}
        </button>
      )}
      {p.error && <p className="mt-2 font-body text-sm text-red-600">{p.error}</p>}

      <div className="mt-3 space-y-1 font-body text-xs text-gray-500">
        <p>Your recording must end by asking them to press 1 if interested.</p>
        {p.callerId && <p>They see your number: {p.callerId}</p>}
      </div>

      <label className="mt-5 block font-label text-sm font-semibold text-on-surface" htmlFor="bulk-calls-name">Campaign name</label>
      <input
        id="bulk-calls-name"
        value={p.name}
        onChange={(e) => p.onName(e.target.value)}
        maxLength={80}
        placeholder="New year offer"
        className="mt-1.5 w-full rounded-xl border-0 bg-surface-low px-4 py-3 font-body text-sm text-on-surface outline-none focus:ring-2 focus:ring-primary"
      />

      <div className="mt-5 flex justify-between">
        <button type="button" onClick={p.onBack} className={backBtn}>Back</button>
        <button type="button" onClick={p.onNext} disabled={!ready} className={primaryBtn}>Next</button>
      </div>
    </StepCard>
  );
}

export function StepConfirm(p: {
  people: number;
  atATime: number;
  minutes: number;
  callingHours?: string | null;
  busy: boolean;
  error: string | null;
  onBack: () => void;
  onStart: () => void;
}) {
  const tiles: [string, string][] = [
    ["People to call", String(p.people)],
    ["Calls at a time", String(p.atATime)],
    ["Time needed", `About ${Math.max(1, Math.round(p.minutes))} min`],
  ];
  return (
    <StepCard step={3} title="Confirm and start">
      <div className="grid grid-cols-3 gap-3">
        {tiles.map(([label, value]) => (
          <div key={label} className="rounded-xl bg-surface-low px-4 py-3">
            <p className="font-headline text-xl font-bold text-on-surface">{value}</p>
            <p className="font-body text-xs text-gray-500">{label}</p>
          </div>
        ))}
      </div>
      <p className="mt-4 font-body text-sm text-gray-700">Calls go out only during calling hours ({p.callingHours || "9 am to 9 pm"}). Each person is called once.</p>
      {p.error && <p className="mt-3 font-body text-sm text-red-600">{p.error}</p>}
      <div className="mt-5 flex justify-between">
        <button type="button" onClick={p.onBack} disabled={p.busy} className={backBtn}>Back</button>
        <button type="button" onClick={p.onStart} disabled={p.busy} className={primaryBtn}>
          {p.busy ? <Loader2 size={14} className="animate-spin" /> : <Phone size={14} />}
          {p.busy ? "Starting…" : "Start calling"}
        </button>
      </div>
    </StepCard>
  );
}
