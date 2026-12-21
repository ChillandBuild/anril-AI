import type { OrderDetail, OrderStage, OrderStageMove, OrderWorkStage } from "@/lib/api";

// The same limits as backend services/order_stages.py.
export const MAX_STAGES = 6;
export const STAGE_NAME_MAX = 30;
export const STAGE_WORDS_MAX = 200;
export const DEFAULT_STAGE = "Working on it";
const DEFAULT_WORDS = "Your order {order} is now at: {stage}. We'll update you at the next step.";
const BLANK = /\{[^{}]*\}/g;

const keyOf = (name: string) => name.trim().replace(/\s+/g, " ").toLowerCase();

/** A stage at the end of the list. A name picked while only the untouched default is there replaces it. */
export function addStage(list: OrderStage[], name: string): OrderStage[] {
  const stage = { name, tell_customer: false, message: "" };
  if (name && list.length === 1 && list[0].name === DEFAULT_STAGE) return [stage];
  return list.length >= MAX_STAGES ? list : [...list, stage];
}

export function moveStage(list: OrderStage[], index: number, by: -1 | 1): OrderStage[] {
  const to = index + by;
  if (to < 0 || to >= list.length) return list;
  const out = [...list];
  [out[index], out[to]] = [out[to], out[index]];
  return out;
}

/** What stops this list from being saved, in plain words; null when it is fine. */
export function stagesProblem(list: OrderStage[]): string | null {
  if (!list.length) return "Keep at least one stage";
  const seen = new Set<string>();
  for (const s of list) {
    const key = keyOf(s.name);
    if (!key) return "Give every stage a name";
    if (seen.has(key)) return `The stage "${s.name.trim()}" is in the list twice`;
    seen.add(key);
    if ((s.message.match(BLANK) ?? []).some((b) => !["{order}", "{stage}"].includes(b.toLowerCase())))
      return `In the message for ${s.name.trim()}, only {order} and {stage} are filled in`;
  }
  return null;
}

/** The message as the customer reads it, both blanks filled. */
export function previewWords(stage: OrderStage, orderNumber: string): string {
  const fill: Record<string, string> = { "{order}": orderNumber, "{stage}": stage.name.trim() || "…" };
  return (stage.message.trim() || DEFAULT_WORDS).replace(/\s+/g, " ").replace(BLANK, (b) => fill[b.toLowerCase()] ?? b);
}

/** The order is in hand and this business has more than one stage to move it through. */
export function canMoveStage(o: OrderDetail): boolean {
  return (o.settings?.stages?.length ?? 0) > 1 && ["none", "working"].includes(o.delivery)
    && o.stage !== "lost" && o.stage !== "quoted" && o.handover !== "taken";
}

/** A courier order says "To pack" unless the business has stages of its own. */
export function showsStage(handover: string | null, at: OrderWorkStage | null | undefined): at is OrderWorkStage {
  return !!at && (handover !== "courier" || at.total > 1 || at.position > 0);
}

export function moveText(m: OrderStageMove): string {
  return `${m.from ? `${m.from} → ` : ""}${m.to}${m.by ? ` by ${m.by}` : ""}`;
}
