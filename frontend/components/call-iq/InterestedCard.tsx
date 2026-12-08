"use client";
import Link from "next/link";
import { Loader2, PhoneIncoming } from "lucide-react";
import { cn } from "@/lib/utils";
import { INDIA_TIME_ZONE, type InterestedItem } from "@/lib/voiceCampaigns";

export type InterestedTab = "waiting" | "mine" | "others" | "done_today";

/** "just now", "4 min", "1 h 5 min". */
export function minsText(m: number): string {
  if (m < 1) return "just now";
  if (m < 60) return `${m} min`;
  return `${Math.floor(m / 60)} h ${m % 60} min`;
}

export function minutesSince(iso: string | null, nowMs: number): number {
  if (!iso) return 0;
  const t = new Date(iso).getTime();
  return Number.isNaN(t) ? 0 : Math.max(0, Math.floor((nowMs - t) / 60000));
}

/** Teal under 15 minutes, amber under an hour, red after. */
function waitChipClass(m: number): string {
  if (m < 15) return "bg-primary-light text-primary-900";
  if (m < 60) return "bg-amber-50 text-amber-800";
  return "bg-red-50 text-red-700";
}

const CHIP = "rounded-full bg-gray-100 px-2.5 py-0.5 font-body text-xs text-on-surface-muted";
const BTN = "inline-flex min-h-11 w-full items-center justify-center gap-2 rounded-xl px-5 font-label text-sm font-bold disabled:opacity-60 sm:w-auto";

function clockOf(iso: string | null): string {
  const d = iso ? new Date(iso) : null;
  if (!d || Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit", hour12: true, timeZone: INDIA_TIME_ZONE });
}

function doneText(item: InterestedItem): string {
  const c = item.last_call;
  const word = (c?.outcome || c?.manual_status || c?.status || "").replace(/_/g, " ").trim();
  return word ? word.charAt(0).toUpperCase() + word.slice(1) : "Done";
}

export function InterestedCard({ item, tab, nowMs, busy, onTake }: {
  item: InterestedItem;
  tab: InterestedTab;
  nowMs: number;
  busy: boolean;
  onTake: (item: InterestedItem) => void;
}) {
  const wait = minutesSince(item.pressed_one_at, nowMs);
  const owner = item.owner_name || "Someone";
  const takeOverAt = clockOf(item.take_over_at);
  const callHref = `/dashboard/telecalling?lead_id=${encodeURIComponent(item.lead_id)}&callback_job_id=${encodeURIComponent(item.job_id)}`;

  let chips: React.ReactNode = null;
  let action: React.ReactNode = null;
  if (tab === "waiting") {
    chips = <span className={cn("rounded-full px-2.5 py-0.5 font-body text-xs font-extrabold", waitChipClass(wait))}>Waiting {minsText(wait)}</span>;
    action = (
      <button type="button" disabled={busy || !item.can_take} onClick={() => onTake(item)} className={cn(BTN, "bg-primary text-white hover:bg-primary-900")}>
        {busy && <Loader2 size={16} className="animate-spin" aria-hidden />}Take
      </button>
    );
  } else if (tab === "mine") {
    chips = <span className="rounded-full bg-primary-light px-2.5 py-0.5 font-body text-xs font-bold text-primary-900">Yours · {item.called_back ? "called back" : "pressed 1"} {minsText(wait)} ago</span>;
    action = <Link href={callHref} className={cn(BTN, "bg-green-600 text-white hover:bg-green-700")}>Call</Link>;
  } else if (tab === "others") {
    chips = (
      <>
        <span className={CHIP}>Taken by <b>{owner}</b></span>
        {!item.called && <span className={cn(CHIP, item.can_take ? "bg-red-50 text-red-700" : "bg-primary-light text-primary-900")}>Not called yet</span>}
      </>
    );
    action = item.can_take ? (
      <button type="button" disabled={busy} onClick={() => onTake(item)} className={cn(BTN, "border border-gray-200 text-on-surface hover:bg-gray-50")}>
        {busy && <Loader2 size={16} className="animate-spin" aria-hidden />}Take over
      </button>
    ) : (
      <p className="max-w-[10rem] text-left font-body text-xs text-on-surface-muted sm:text-right">
        {item.called ? `${owner} is working on it` : takeOverAt ? `${owner}'s until ${takeOverAt}` : `${owner}'s for now`}
      </p>
    );
  } else {
    chips = (
      <>
        <span className="rounded-full bg-green-50 px-2.5 py-0.5 font-body text-xs font-bold text-green-700">{doneText(item)}</span>
        {item.owner_name && <span className={CHIP}>by {item.owner_name}</span>}
      </>
    );
  }

  return (
    <li className="grid grid-cols-1 items-center gap-3 rounded-2xl border border-gray-100 bg-white p-4 shadow-sm sm:grid-cols-[minmax(0,1fr)_auto]">
      <div className="min-w-0">
        <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-1">
          <b className="font-headline text-[15px] text-on-surface">{item.name || "No name"}</b>
          <span className="whitespace-nowrap font-body text-sm tabular-nums text-on-surface-muted">{item.phone}</span>
        </div>
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          {chips}
          {item.called_back && tab !== "mine" && (
            <span className="inline-flex items-center gap-1 rounded-full bg-primary-light px-2.5 py-0.5 font-body text-xs font-bold text-primary-900">
              <PhoneIncoming size={12} aria-hidden /> Called back
            </span>
          )}
          {item.campaign_name && <span className={CHIP}>{item.campaign_name}</span>}
        </div>
      </div>
      {action}
    </li>
  );
}
