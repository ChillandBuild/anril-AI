// v9.2 #184 Activity log (Team & roles): plain words for each row, the filter choices, and the "money" rows
// (refunds, discounts, advance changes, the day's cash closing) that are shown pale yellow. Rupee figures only when
// the viewer may see money and the server did not take them out (amounts_hidden).
// Wave 6 (P113): cash closings, downloads, price and stock changes, lead moves and shared call tips.
import { formatRupees } from "@/lib/reportsApi";

export type ActivityEntry = {
  action: string;
  metadata: Record<string, unknown> | null;
  money?: boolean;
  amounts_hidden?: boolean;
};

export const ACTIVITY_TYPE_LABELS: Record<string, string> = {
  team: "Team changes",
  roles: "Role changes",
  money: "Money (refunds, discounts, advance, closing the day, cost price switch)",
  login: "Logins",
  downloads: "Downloads",
  stock: "Prices & stock",
  leads: "Lead moves & call tips",
  claude: "Anril AI connector",
  owner_wa: "Anril in WhatsApp",
};

const ACTION_WORDS: Record<string, string> = {
  "order.refund": "Refund given",
  "order.refund_failed": "Razorpay refund failed",
  "order.discount": "Discount given on a bill",
  "order.advance_changed": "Advance changed",
  "auth.login": "Signed in",
  "day.closed": "Closed the day",
  "catalog.price_changed": "Changed price",
  "stock.corrected": "Corrected stock",
  "catalog.price_list": "Updated prices from a list",
  "stock.count_finished": "Finished a stock count",
  "leads.download": "Downloaded a list",
  "leads.move": "Moved leads",
  "call.tip_shared": "Shared a call tip",
  "owner_wa.connected": "Connected a phone to Anril in WhatsApp",
  "owner_wa.disconnected": "Disconnected a phone from Anril in WhatsApp",
  "owner_wa.change": "Changed something from WhatsApp",
  "owner_wa.undo": "Undid a change from WhatsApp",
  "owner_wa.failed": "Tried a change from WhatsApp, it didn't go through",
  "settings.cost_privacy": "Changed 'Only I can see cost price and profit'",
};

const COMBO_LABELS: Record<string, string> = { "login,downloads": "Logins & downloads" };

export function typeOptions(allowed: string[] | undefined, current?: string): { value: string; label: string }[] {
  const list = (allowed ?? ["team", "roles", "login"]).filter((t) => t in ACTIVITY_TYPE_LABELS);
  const opts = [{ value: "", label: "Everything" }, ...list.map((value) => ({ value, label: ACTIVITY_TYPE_LABELS[value] }))];
  // a quick filter can pick several kinds at once (login,downloads): keep it in the list so the dropdown shows it
  if (current && current.includes(",") && !opts.some((o) => o.value === current)) {
    opts.push({ value: current, label: COMBO_LABELS[current] ?? current.split(",").map((t) => ACTIVITY_TYPE_LABELS[t] ?? t).join(" & ") });
  }
  return opts;
}

export type QuickFilter = { key: string; label: string; type?: string };

/** The one-tap filters above the list: Today always, then each kind only when the server allows it. */
export function quickFilters(allowed: string[] | undefined): QuickFilter[] {
  const kinds = new Set(allowed ?? []);
  const out: QuickFilter[] = [{ key: "today", label: "Today" }];
  if (kinds.has("money")) out.push({ key: "money", label: "Money", type: "money" });
  if (kinds.has("stock")) out.push({ key: "stock", label: "Prices & stock", type: "stock" });
  const logins = ["login", "downloads"].filter((k) => kinds.has(k));
  if (logins.length) out.push({ key: "logins", label: logins.length === 2 ? "Logins & downloads" : ACTIVITY_TYPE_LABELS[logins[0]], type: logins.join(",") });
  return out;
}

export function actionLabel(action: string): string {
  return ACTION_WORDS[action] ?? action;
}

export function isMoneyRow(e: ActivityEntry): boolean {
  return e.money === true || e.action in { "order.refund": 1, "order.refund_failed": 1, "order.discount": 1, "order.advance_changed": 1, "day.closed": 1, "settings.cost_privacy": 1 };
}

function num(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

function text(v: unknown): string | null {
  return typeof v === "string" && v.trim() ? v.trim() : null;
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** A cash closing that did not match (the owner gets an alert for it). */
export function ownerAlerted(e: ActivityEntry): boolean {
  if (e.action !== "day.closed") return false;
  const diff = num(e.metadata?.difference_paise);
  return diff !== null && diff !== 0;
}

/** Pale yellow rows: money rows, except a cash closing that matched. */
export function isHighlighted(e: ActivityEntry): boolean {
  if (e.action === "day.closed") return ownerAlerted(e);
  return isMoneyRow(e);
}

/** The bold line of a row: a full plain sentence where the row has one, else the action's name. */
export function activitySentence(e: ActivityEntry, canSeeMoney: boolean): string {
  const m = e.metadata ?? {};
  const money = canSeeMoney && !e.amounts_hidden;
  const rupees = (v: unknown) => (money && num(v) !== null ? formatRupees(num(v)) : null);
  const head = actionLabel(e.action);
  if (e.action === "day.closed") {
    const diff = num(m.difference_paise);
    if (!money || diff === null) return head;
    if (diff === 0) return `${head}: Cash matched`;
    const counted = rupees(m.counted_paise);
    const expected = rupees(m.expected_paise);
    const both = counted && expected ? ` (counted ${counted}, expected ${expected})` : "";
    return `${head}: Cash ${formatRupees(Math.abs(diff))} ${diff < 0 ? "short" : "over"}${both}`;
  }
  if (e.action === "settings.cost_privacy") {
    if (typeof m.on !== "boolean") return head;
    return `Turned ${m.on ? "on" : "off"} 'Only I can see cost price and profit'`;
  }
  if (e.action === "catalog.price_changed") {
    const item = [text(m.item_name), text(m.variant) ? `(${text(m.variant)})` : null].filter(Boolean).join(" ");
    const from = rupees(m.from_paise);
    const to = rupees(m.to_paise);
    const change = from && to ? `${from} → ${to}` : to ? `now ${to}` : null;
    const words = [item || null, change].filter(Boolean).join(" ");
    return words ? `${head}: ${words}` : head;
  }
  if (e.action === "stock.corrected") {
    const item = [text(m.item_name), text(m.variant) ? `(${text(m.variant)})` : null].filter(Boolean).join(" ");
    const from = num(m.from);
    const to = num(m.to);
    const change = from !== null && to !== null ? `${from} → ${to}` : null;
    const words = [item || null, change, text(m.why) ? `(${text(m.why)})` : null].filter(Boolean).join(" ");
    return words ? `${head}: ${words}` : head;
  }
  if (e.action === "catalog.price_list") {
    const updated = num(m.updated);
    return updated === null ? head : `${head}: ${updated} changed`;
  }
  if (e.action === "leads.download") {
    const list = text(m.list);
    const rows = num(m.rows);
    if (!list) return head;
    return `Downloaded ${list}${rows === null ? "" : ` (${plural(rows, "row", "rows")})`}`;
  }
  if (e.action === "leads.move") {
    const moved = num(m.moved);
    if (moved === null) return head;
    const names = (Array.isArray(m.to) ? m.to : [])
      .map((t) => (t && typeof t === "object" ? text((t as Record<string, unknown>).name) : null))
      .filter(Boolean);
    return `Moved ${plural(moved, "lead", "leads")}${names.length ? ` to ${names.join(", ")}` : ""}`;
  }
  if (e.action === "call.tip_shared") {
    const name = text(m.caller_name);
    return name ? `${head} with ${name}` : head;
  }
  if (e.action === "owner_wa.change" || e.action === "owner_wa.undo" || e.action === "owner_wa.failed") {
    const what = text(m.result);
    return what ? `${head}: ${what.replace(/\s*\n\s*/g, " · ")}` : head;
  }
  return head;
}

// Rows whose whole story is in activitySentence: no second line.
const SENTENCE_ONLY = new Set(["day.closed", "catalog.price_changed", "stock.corrected", "catalog.price_list",
  "leads.download", "leads.move", "call.tip_shared", "owner_wa.change", "owner_wa.undo", "owner_wa.failed"]);

export function activityDetail(e: ActivityEntry, canSeeMoney: boolean): string {
  const m = e.metadata ?? {};
  const money = canSeeMoney && !e.amounts_hidden;
  const join = (parts: (string | null)[]) => parts.filter(Boolean).join(" · ");
  if (SENTENCE_ONLY.has(e.action)) return "";
  if (e.action === "stock.count_finished") {
    const changed = num(m.changed);
    const loss = money ? num(m.loss_paise) : null;
    const gain = money ? num(m.gain_paise) : null;
    return join([
      changed === null ? null : `${changed} changed`,
      loss ? `${formatRupees(loss)} lost` : null,
      gain ? `${formatRupees(gain)} found` : null,
    ]);
  }
  if (isMoneyRow(e)) {
    if (!canSeeMoney) return "";
    if (e.action === "order.refund") {
      const amount = num(m.amount_paise);
      return join([amount === null ? null : formatRupees(amount), text(m.method), text(m.reason), text(m.order) ? `order ${text(m.order)}` : null]);
    }
    if (e.action === "order.discount") {
      const off = num(m.discount_paise);
      const total = num(m.subtotal_paise);
      return join([off === null ? null : `${formatRupees(off)} off${total === null ? "" : ` a ${formatRupees(total)} ${text(m.kind) ?? "bill"}`}`]);
    }
    if (e.action === "order.advance_changed") {
      const from = num(m.from_paise);
      const to = num(m.to_paise);
      return join([from !== null && to !== null ? `${formatRupees(from)} to ${formatRupees(to)}` : null, text(m.note)]);
    }
  }
  if (e.action === "auth.login") {
    return join([text(m.ip) ? `from ${text(m.ip)}` : null, text(m.device)]);
  }
  return Object.entries(m)
    .filter(([k, v]) => v !== null && v !== undefined && v !== "********" && !(!money && k.endsWith("_paise")))
    .map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`)
    .join(" · ");
}
