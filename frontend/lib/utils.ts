import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";
import { parsePhoneNumberFromString } from "libphonenumber-js/min";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function formatPhone(phone: string | null | undefined) {
  if (!phone) return "—";
  const raw = String(phone).trim();
  let candidate = raw;
  if (!raw.startsWith("+")) {
    const digits = raw.replace(/\D/g, "");
    if (digits.length >= 11) candidate = `+${digits}`;
    else if (digits.length === 10) {
      const parsed = parsePhoneNumberFromString(digits, "IN");
      return parsed && parsed.isValid() ? parsed.formatInternational() : raw;
    }
  }
  const parsed = parsePhoneNumberFromString(candidate);
  return parsed && parsed.isValid() ? parsed.formatInternational() : raw;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

const IST_PARTS = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Kolkata", day: "numeric", month: "numeric", year: "numeric",
});

/** Day, month (0-11) and year of a moment as the calendar reads in India, wherever this runs
 *  (server pages run in UTC, which is still yesterday until 05:30 IST). */
function istDay(d: Date): { day: number; month: number; year: number } {
  const parts = Object.fromEntries(IST_PARTS.formatToParts(d).map((p) => [p.type, p.value]));
  return { day: Number(parts.day), month: Number(parts.month) - 1, year: Number(parts.year) };
}

/** "25 Nov 2026" (India's calendar day); with short:true the year is dropped when it is this year.
 *  A bare "2026-11-25" is that day, not midnight UTC. */
export function formatDate(
  value: string | Date | null | undefined,
  opts?: { short?: boolean },
): string {
  if (!value) return "—";
  const bare = typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value);
  const d = value instanceof Date ? value : new Date(bare ? `${value}T12:00:00+05:30` : value);
  if (Number.isNaN(d.getTime())) return "—";
  const { day, month, year } = istDay(d);
  const base = `${day} ${MONTHS[month]}`;
  if (opts?.short && year === istDay(new Date()).year) return base;
  return `${base} ${year}`;
}

export function timeAgo(dateStr: string) {
  const diff = Date.now() - new Date(dateStr).getTime();
  const m = Math.floor(diff / 60000);
  if (m < 1) return "just now";
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ago`;
  return `${Math.floor(h / 24)}d ago`;
}

export function formatDateTime(dateStr: string): string {
  const d = new Date(dateStr);
  const datePart = formatDate(d);
  const timePart = d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });
  return `${datePart}, ${timePart}`;
}

/** Today's calendar date in IST, as YYYY-MM-DD.
 *  `new Date().toISOString().slice(0, 10)` returns UTC's date, which is still
 *  yesterday until 05:30 IST -- date pickers defaulting to it opened on the
 *  wrong day every early morning. */
export function istTodayIso(): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(new Date());
}

export function formatIST(dateStr: string): string {
  return new Date(dateStr).toLocaleTimeString("en-IN", {
    timeZone: "Asia/Kolkata",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

/** WhatsApp-style timestamp for conversation lists.
 *  Today → "14:32", Yesterday → "Yesterday", older → "31 Jul", different year → "31 Jul 2025" */
export function formatConvoTime(dateStr: string): string {
  const now = new Date();
  const date = new Date(dateStr);

  // Compare in IST
  const nowIST = new Date(now.toLocaleString("en-US", { timeZone: "Asia/Kolkata" }));
  const dateIST = new Date(date.toLocaleString("en-US", { timeZone: "Asia/Kolkata" }));

  const isToday = nowIST.toDateString() === dateIST.toDateString();

  const yesterday = new Date(nowIST);
  yesterday.setDate(yesterday.getDate() - 1);
  const isYesterday = yesterday.toDateString() === dateIST.toDateString();

  if (isToday) {
    return formatIST(dateStr);
  }
  if (isYesterday) {
    return "Yesterday";
  }
  if (nowIST.getFullYear() === dateIST.getFullYear()) {
    return dateIST.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
  }
  return dateIST.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

export function isActive(pathname: string, href: string): boolean {
  return pathname === href || pathname.startsWith(`${href}/`);
}

/** SMS is on and no other product is (WhatsApp, messaging, telecalling): such clients land on the SMS dashboard. */
export function isSmsOnly(enabledFeatures: string[]): boolean {
  const otherProduct = (f: string) =>
    f === "whatsapp" || f === "outbound_messaging" || f === "inbound_messaging" || f.startsWith("telecalling");
  return enabledFeatures.includes("sms") && !enabledFeatures.some(otherProduct);
}

export function getHomeHref(role: "owner" | "caller" | null): string {
  return role === "caller" ? "/dashboard/profile" : "/dashboard";
}

/** Compact elapsed time for escalation SLAs: "42m", "3h 10m", "18d 8h".
 *  Falls back to "—" for a missing or negative span rather than rendering
 *  a nonsense duration. */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || seconds < 0) return "—";
  const m = Math.floor(seconds / 60);
  if (m < 1) return "<1m";
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ${m % 60}m`;
  const d = Math.floor(h / 24);
  return `${d}d ${h % 24}h`;
}

/** Seconds elapsed since an ISO timestamp, floored at zero so a clock skew
 *  between the browser and Supabase can't render a negative wait. */
export function secondsSince(dateStr: string | null | undefined): number | null {
  if (!dateStr) return null;
  const diff = Math.floor((Date.now() - new Date(dateStr).getTime()) / 1000);
  return Number.isFinite(diff) ? Math.max(diff, 0) : null;
}

/** Plain-text preview of a message: drops markdown stars (**bold**, *italic*). */
export function stripMarkdown(text: string | null | undefined): string {
  return (text ?? "").replace(/\*\*([^*]+)\*\*/g, "$1").replace(/\*([^*\n]+)\*/g, "$1");
}
