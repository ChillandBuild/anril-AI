"use client";
import { useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { CalendarClock, ClipboardList, Clock, FileSpreadsheet, Loader2, Phone, Users } from "lucide-react";
import { Select } from "@/components/ui/Select";
import { cn } from "@/lib/utils";
import { batchDay } from "@/lib/voiceCampaignsCopy";
import { nextCallingStartText, type CampaignSummary, type InterestedAssign, type KeyRow, type OnInterested, type VoiceGroup, type VoicePreview, type VoiceTelecallers } from "@/lib/voiceCampaigns";
import { CopiedTag, OtherKeys, WhenToStart } from "./BulkCallsKeys";
import type { ConfirmAi } from "./BulkCallsAiFields";

export const primaryBtn = "inline-flex items-center gap-2 rounded-xl bg-primary px-6 py-2.5 font-label text-sm font-semibold text-white shadow-sm transition-colors hover:bg-primary/90 disabled:cursor-not-allowed disabled:opacity-50";
export const secondaryBtn = "inline-flex items-center gap-2 rounded-xl border border-gray-200 px-5 py-2.5 font-label text-sm font-semibold text-on-surface hover:bg-surface-low disabled:opacity-50";
export const backBtn = "rounded-xl px-4 py-2.5 font-label text-sm text-on-surface-muted transition-colors hover:bg-surface-low";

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

/** Under the group picker: where to make a group when none fits. */
function MakeGroupHint() {
  return (
    <p className="mt-2 font-body text-xs text-gray-500">
      No group for this?{" "}
      <Link href="/dashboard/leads?tab=groups" className="font-semibold text-primary hover:underline">Make one in Customers › Groups</Link>
    </p>
  );
}

export type AudienceSource = "group" | "file" | "paste";

export type AudiencePickerProps = {
  groups: VoiceGroup[] | null;
  groupsError: string | null;
  source: AudienceSource;
  onSource: (s: AudienceSource) => void;
  groupId: string;
  onGroup: (id: string) => void;
  fileName: string | null;
  onFile: (f: File) => void;
  fileError: string | null;
  pasteText: string;
  onPaste: (text: string) => void;
  pasteError: string | null;
  /** Extra CSV columns kept for each person (up to 5), shown as "Also keeping: ...". */
  keptColumns: string[];
  /** skipped_already is set by "+ Add numbers": people already in the campaign. */
  preview: (VoicePreview & { skipped_already?: number }) | null;
  previewLoading: boolean;
  previewError: string | null;
  /** "+ Add numbers": "will be added" instead of "will be called". */
  adding?: boolean;
};

/** Group / file / paste and the live count under it. Used by step 1 and by "+ Add numbers". */
export function AudiencePicker(p: AudiencePickerProps) {
  const fileRef = useRef<HTMLInputElement>(null);
  const choices: { value: AudienceSource; label: string; icon: ReactNode }[] = [
    { value: "group", label: "Saved group", icon: <Users size={16} /> },
    { value: "file", label: "Upload a file", icon: <FileSpreadsheet size={16} /> },
    { value: "paste", label: "Paste numbers", icon: <ClipboardList size={16} /> },
  ];
  const pv = p.preview;

  return (
    <>
      <div className="grid gap-3 sm:grid-cols-3">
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
            <>
              <p className="font-body text-sm text-gray-500">{p.groupsError ?? "You have no saved groups yet. Upload a file instead."}</p>
              {!p.groupsError && <MakeGroupHint />}
            </>
          ) : (
            <>
              <Select
                aria-label="Saved group"
                value={p.groupId}
                onChange={p.onGroup}
                placeholder="Pick a group"
                options={p.groups.map((g) => ({ value: g.id, label: `${g.name} (${g.member_count})`, text: g.name }))}
              />
              <MakeGroupHint />
            </>
          )
        ) : p.source === "paste" ? (
          <div>
            <textarea
              aria-label="Phone numbers to call"
              value={p.pasteText}
              onChange={(e) => p.onPaste(e.target.value)}
              rows={6}
              placeholder={"9876543210, Priya\n9811122233"}
              className="w-full rounded-xl border border-gray-200 px-3 py-2 font-body text-sm text-on-surface focus:border-primary focus:outline-none"
            />
            <p className="mt-2 font-body text-xs text-gray-500">One person per line. Add a name after a comma if you like.</p>
            {p.pasteError && <p className="mt-2 font-body text-sm text-red-600">{p.pasteError}</p>}
          </div>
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
            {p.keptColumns.length > 0 && !p.fileError && (
              <p className="mt-2 font-body text-xs text-gray-500">Also keeping: {p.keptColumns.join(", ")}</p>
            )}
            {p.fileError && <p className="mt-2 font-body text-sm text-red-600">{p.fileError}</p>}
          </div>
        )}
      </div>

      <div className="mt-4 space-y-1 font-body text-sm text-gray-700" aria-live="polite">
        {p.previewLoading && <p className="flex items-center gap-2 text-gray-500"><Loader2 size={14} className="animate-spin" /> Checking the list…</p>}
        {p.previewError && <p className="text-red-600">{p.previewError}</p>}
        {pv && !p.previewLoading && (
          <>
            <p className="font-medium text-on-surface">{pv.total} {plural(pv.total, "person", "people")} will be {p.adding ? "added" : "called"}.</p>
            {!!pv.skipped_already && (
              <p>{pv.skipped_already} {plural(pv.skipped_already, "person is", "people are")} already in this campaign and will be skipped.</p>
            )}
            {pv.skipped_do_not_call > 0 && (
              <p>{pv.skipped_do_not_call} {plural(pv.skipped_do_not_call, "person who asked", "people who asked")} not to be called {plural(pv.skipped_do_not_call, "is", "are")} skipped automatically.</p>
            )}
            {pv.skipped_invalid > 0 && (
              <p>{pv.skipped_invalid} {plural(pv.skipped_invalid, "number is", "numbers are")} not valid and will be skipped.</p>
            )}
            {pv.total === 0 && <p className="text-amber-700">{p.adding ? "No one new in this list can be added." : "No one in this list can be called."}</p>}
          </>
        )}
      </div>

    </>
  );
}

/** Step 1's "Start from": a blank campaign, or an old campaign's recording, keys and press-1 choice.
 * Example: pick "New year offer" -> the note says what was copied; the people picked below stay as they are. */
export function StartFrom(p: {
  campaigns: CampaignSummary[];
  fromId: string | null;
  note: string | null;
  error: string | null;
  onBlank: () => void;
  onCopy: (id: string) => void;
}) {
  const [picked, setPicked] = useState(false);
  const copying = picked || p.fromId !== null;   // fromId can arrive after mount (copied from Home)
  const radio = (on: boolean, label: string, pick: () => void) => (
    <label className={cn(
      "flex cursor-pointer items-center gap-2.5 rounded-xl border px-4 py-2.5 font-label text-sm font-semibold text-on-surface",
      on ? "border-primary bg-primary-50" : "border-gray-200 hover:bg-surface-low",
    )}>
      <input type="radio" name="bulk-calls-start-from" checked={on} onChange={pick} className="h-4 w-4 accent-primary" />
      {label}
    </label>
  );
  return (
    <fieldset className="mb-5 rounded-xl border border-gray-100 p-4">
      <legend className="px-1 font-label text-sm font-semibold text-on-surface">Start from</legend>
      <div className="grid gap-2 sm:grid-cols-2">
        {radio(!copying, "Blank", () => { setPicked(false); p.onBlank(); })}
        {radio(copying, "Copy an old campaign", () => setPicked(true))}
      </div>
      {copying && (
        <div className="mt-3">
          <Select
            aria-label="Campaign to copy"
            value={p.fromId ?? ""}
            onChange={p.onCopy}
            placeholder="Pick a campaign"
            options={p.campaigns.map((c) => ({ value: c.id, label: `${c.name} · ${batchDay(c.created_at)}`, text: c.name }))}
          />
        </div>
      )}
      {copying && p.note && <p className="mt-3 rounded-xl bg-primary-50 px-4 py-3 font-body text-sm text-primary-700">{p.note}</p>}
      {p.error && <p role="alert" className="mt-3 font-body text-sm text-red-600">{p.error}</p>}
    </fieldset>
  );
}

export function StepAudience(p: AudiencePickerProps & { onNext: () => void; onCancel: () => void; top?: ReactNode }) {
  const ready = !!p.preview && p.preview.total > 0 && !p.previewLoading;
  return (
    <StepCard step={1} title="Who should get this call?">
      {p.top}
      <AudiencePicker {...p} />
      <div className="mt-5 flex justify-between">
        <button type="button" onClick={p.onCancel} className={backBtn}>Cancel</button>
        <button type="button" onClick={p.onNext} disabled={!ready} className={primaryBtn}>Next</button>
      </div>
    </StepCard>
  );
}

/** "2 telecallers are free right now: Lakshmi, Kumar." or null when nobody is. */
function freeNowHint(t: VoiceTelecallers): string | null {
  if (t.free_now <= 0) return null;
  const names = t.free_names.slice(0, 3).join(", ");
  const lead = `${t.free_now} ${plural(t.free_now, "telecaller is", "telecallers are")} free right now`;
  return names ? `${lead}: ${names}.` : `${lead}.`;
}

/** The hint under the "connect" option: who is free right now, or what happens when nobody is. */
function connectHint(t: VoiceTelecallers): string | null {
  const free = freeNowHint(t);
  if (free) return free;
  if (t.with_mobile > 0) return "No telecaller is free right now. People who press 1 will go to the call-back list until one is.";
  return null;
}

function OnInterestedChoice(p: {
  value: OnInterested;
  onChange: (v: OnInterested) => void;
  assign: InterestedAssign;
  onAssign: (v: InterestedAssign) => void;
  telecallers: VoiceTelecallers;
  disabled: boolean;
  ai?: ConfirmAi;
  copied?: boolean;
}) {
  const noMobile = p.telecallers.with_mobile === 0;
  const options: { value: OnInterested; label: string; help: string; off: boolean }[] = [
    { value: "callback", label: "Add to the call-back list", help: "A telecaller rings them back from the dashboard.", off: false },
    {
      value: "connect",
      label: "Connect to a telecaller right away",
      help: noMobile
        ? "Add a mobile number for a telecaller in Team to use this."
        : "Rings a free telecaller's mobile. If nobody picks up, they go to the call-back list.",
      off: noMobile,
    },
  ];
  if (p.ai?.option) options.push({ value: "ai", label: "AI agent", help: p.ai.option.help, off: p.ai.option.off });
  const hint = p.value === "connect" && !noMobile ? connectHint(p.telecallers) : null;
  // Connect falls back to the call-back list when nobody is free, so both choices need to say who gets those people.
  const showAssign = p.value === "callback" || p.value === "connect";
  const assignOptions: { value: InterestedAssign; label: string }[] = [
    { value: "shared", label: "Shared list: any telecaller takes them" },
    { value: "auto", label: "Give to a free telecaller automatically" },
  ];
  const autoHint = p.value === "callback" && p.assign === "auto" ? freeNowHint(p.telecallers) : null;
  return (
    <fieldset className="mt-5" disabled={p.disabled}>
      <legend className="flex items-center gap-2 font-label text-sm font-semibold text-on-surface">{p.ai?.legend ?? "When someone presses 1"}{p.copied && <CopiedTag />}</legend>
      <div className="mt-2 space-y-2">
        {options.map((o) => {
          const checked = p.value === o.value;
          return (
            <label
              key={o.value}
              className={cn(
                "flex items-start gap-3 rounded-xl border px-4 py-3 transition-colors",
                checked ? "border-primary bg-primary-50" : "border-gray-200",
                o.off || p.disabled ? "cursor-not-allowed opacity-60" : "cursor-pointer hover:bg-surface-low",
              )}
            >
              <input
                type="radio"
                name="bulk-calls-on-interested"
                value={o.value}
                checked={checked}
                disabled={o.off}
                onChange={() => p.onChange(o.value)}
                className="mt-1 h-4 w-4 shrink-0 accent-primary"
              />
              <span className="min-w-0">
                <span className="block font-label text-sm font-semibold text-on-surface">{o.label}</span>
                <span className="block font-body text-xs text-gray-500">{o.help}</span>
              </span>
            </label>
          );
        })}
      </div>
      {showAssign && (
        <fieldset className="mt-3 ml-7" disabled={p.disabled}>
          {p.value === "connect" && <legend className="font-label text-sm font-semibold text-on-surface">If nobody is free:</legend>}
          <div className="mt-1 space-y-1.5">
            {assignOptions.map((o) => (
              <label
                key={o.value}
                className={cn("flex items-center gap-2 font-body text-sm text-on-surface", p.disabled ? "cursor-not-allowed opacity-60" : "cursor-pointer")}
              >
                <input
                  type="radio"
                  name="bulk-calls-interested-assign"
                  value={o.value}
                  checked={p.assign === o.value}
                  onChange={() => p.onAssign(o.value)}
                  className="h-4 w-4 shrink-0 accent-primary"
                />
                {o.label}
              </label>
            ))}
          </div>
          {autoHint && <p className="mt-1.5 ml-6 font-body text-sm text-gray-700" aria-live="polite">{autoHint}</p>}
        </fieldset>
      )}
      {hint && <p className="mt-2 font-body text-sm text-gray-700" aria-live="polite">{hint}</p>}
    </fieldset>
  );
}

export function StepConfirm(p: {
  people: number;
  atATime: number;
  minutes: number;
  callingHours?: string | null;
  busy: boolean;
  error: string | null;
  onInterested: OnInterested;
  onOnInterested: (v: OnInterested) => void;
  interestedAssign: InterestedAssign;
  onInterestedAssign: (v: InterestedAssign) => void;
  keyRows: KeyRow[];
  onKeyRows: (rows: KeyRow[]) => void;
  telecallers: VoiceTelecallers;
  ai?: ConfirmAi;
  /** False when the campaign already exists (call-the-no-answers-again): its choices are not ours to change. */
  showChoice: boolean;
  /** True once a draft exists, so a later pick would not reach it. */
  choiceLocked: boolean;
  when: "now" | "later";
  onWhen: (w: "now" | "later") => void;
  scheduleAt: string;
  onScheduleAt: (v: string) => void;
  /** The most this campaign can cost, whole rupees. */
  costInr: number;
  /** Copying an old campaign: its press-1 and keys choices get a "Copied" tag (still editable). */
  copied?: boolean;
  onBack: () => void;
  onStart: () => void;
}) {
  const tiles: [string, string][] = [
    ["People to call", String(p.people)],
    ["Calls at a time", String(p.atATime)],
    ["Time needed", p.ai?.minutesText ?? `About ${Math.max(1, Math.round(p.minutes))} min`],
    ["Costs at most", `₹${(p.ai?.costInr ?? p.costInr).toLocaleString("en-IN")}`],
  ];
  const later = p.when === "later";
  const heldUntil = later ? null : nextCallingStartText();
  return (
    <StepCard step={3} title="Confirm and start">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {tiles.map(([label, value]) => (
          <div key={label} className="rounded-xl bg-surface-low px-4 py-3">
            <p className="font-headline text-xl font-bold text-on-surface">{value}</p>
            <p className="font-body text-xs text-gray-500">{label}</p>
          </div>
        ))}
      </div>
      <p className="mt-4 font-body text-sm text-gray-700">Calls go out only during calling hours ({p.callingHours || "9 am to 9 pm"}). Each person is called once.</p>
      {p.showChoice && (
        <>
          <OnInterestedChoice
            value={p.onInterested}
            onChange={p.onOnInterested}
            assign={p.interestedAssign}
            onAssign={p.onInterestedAssign}
            telecallers={p.telecallers}
            disabled={p.busy || p.choiceLocked}
            ai={p.ai}
            copied={p.copied}
          />
          {p.ai?.fields}
          {p.ai?.mode !== "ai" && (
          <OtherKeys
            rows={p.keyRows}
            onChange={p.onKeyRows}
            canConnect={p.telecallers.with_mobile > 0}
            disabled={p.busy || p.choiceLocked}
            copied={p.copied}
          />
          )}
        </>
      )}
      <WhenToStart
        when={p.when}
        onWhen={p.onWhen}
        at={p.scheduleAt}
        onAt={p.onScheduleAt}
        callingHours={p.callingHours || "9 am to 9 pm"}
        disabled={p.busy}
      />
      {heldUntil && (
        <p className="mt-3 flex items-start gap-1.5 rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 font-body text-sm text-amber-800">
          <Clock size={14} className="mt-0.5 shrink-0" />
          Calls only go out 9 am to 9 pm India time, so the first call rings at {heldUntil}. Or pick Schedule for later.
        </p>
      )}
      {p.error && <p role="alert" className="mt-3 font-body text-sm text-red-600">{p.error}</p>}
      <div className="mt-5 flex justify-between">
        <button type="button" onClick={p.onBack} disabled={p.busy} className={backBtn}>Back</button>
        <button type="button" onClick={p.onStart} disabled={p.busy} className={primaryBtn}>
          {p.busy ? <Loader2 size={14} className="animate-spin" /> : later ? <CalendarClock size={14} /> : <Phone size={14} />}
          {p.busy ? (later ? "Scheduling…" : "Starting…") : later ? "Schedule calls" : heldUntil ? "Queue for 9 am" : "Start calling"}
        </button>
      </div>
    </StepCard>
  );
}
