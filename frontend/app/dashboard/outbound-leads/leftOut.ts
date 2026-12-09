// Helpers for the Confirm-step list of people left out of a send, whom the client can tick to send to anyway.

export type LeftOutReason = "said_stop" | "said_no" | "no_reply" | "weekly_limit";

// From POST /upload/reach-preview: why each person is left out right now.
export type LeftOutPerson = {
  phone: string;
  name: string | null;
  reasons: {
    said_stop?: "all" | "tag";
    said_no?: string; // when they said no (ISO time)
    no_reply?: number; // messages in a row with no reply
    weekly_limit?: number; // broadcasts already sent to them this week
  };
};

// The order the server checks them in.
export const REASONS: LeftOutReason[] = ["said_stop", "said_no", "no_reply", "weekly_limit"];

export const REASON_LABEL: Record<LeftOutReason, string> = {
  said_stop: "Opted out",
  said_no: "Said no",
  no_reply: "Not replying",
  weekly_limit: "Weekly limit",
};

const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function dayLabel(iso: string): string {
  const [y, m, d] = iso.split("-").map(Number);
  const date = new Date(Date.UTC(y, m - 1, d));
  return `${DAYS[date.getUTCDay()]} ${d} ${MONTHS[m - 1]}`;
}

/** "2026-11-15", "2026-11-21" -> "Sun 15 Nov – Sat 21 Nov" */
export function weekRangeLabel(start: string, end: string): string {
  return `${dayLabel(start)} – ${dayLabel(end)}`;
}

/** Case-insensitive on name; digits-only on phone (spaces and "+" in the query are ignored). */
export function matchPeople<T extends { phone: string; name: string | null }>(people: T[], query: string): T[] {
  const q = query.trim().toLowerCase();
  if (!q) return people;
  const digits = q.replace(/\D/g, "");
  return people.filter(
    (p) => (p.name ?? "").toLowerCase().includes(q) || (digits !== "" && p.phone.replace(/\D/g, "").includes(digits)),
  );
}

/** Adds (on) or removes (off) every phone in `shown`; picks outside `shown` are left alone. */
export function toggleAll(picked: Set<string>, shown: { phone: string }[], on: boolean): Set<string> {
  const next = new Set(picked);
  for (const p of shown) {
    if (on) next.add(p.phone);
    else next.delete(p.phone);
  }
  return next;
}

/** Drops picks that are no longer in the list (after a re-preview). */
export function keepKnown(picked: Set<string>, people: { phone: string }[]): Set<string> {
  const known = new Set(people.map((p) => p.phone));
  return new Set(Array.from(picked).filter((ph) => known.has(ph)));
}

/** "All" plus one tab per reason someone has. A person with two reasons counts under both. */
export function tabsFor(people: LeftOutPerson[]): { key: "all" | LeftOutReason; label: string; count: number }[] {
  const tabs: { key: "all" | LeftOutReason; label: string; count: number }[] = [{ key: "all", label: "All", count: people.length }];
  for (const key of REASONS) {
    const count = people.filter((p) => p.reasons[key] !== undefined).length;
    if (count > 0) tabs.push({ key, label: REASON_LABEL[key], count });
  }
  return tabs;
}

function shortDate(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : `${d.getDate()} ${MONTHS[d.getMonth()]}`;
}

function detail(key: LeftOutReason, r: LeftOutPerson["reasons"]): string {
  if (key === "said_stop") return r.said_stop === "tag" ? "This tag" : "All messages";
  if (key === "said_no") return shortDate(r.said_no ?? "");
  if (key === "no_reply") return `${r.no_reply} unanswered`;
  return `${r.weekly_limit} this week`;
}

/** One chip per reason, in the order the server checks them: "Said no · 2 Dec". */
export function reasonChips(reasons: LeftOutPerson["reasons"]): { key: LeftOutReason; text: string }[] {
  return REASONS.filter((k) => reasons[k] !== undefined).map((key) => {
    const more = detail(key, reasons);
    return { key, text: more ? `${REASON_LABEL[key]} · ${more}` : REASON_LABEL[key] };
  });
}
