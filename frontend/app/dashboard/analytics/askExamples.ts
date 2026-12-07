import type { OverviewKind } from "./overviewCardOrder";

type Example = { q: string; money?: boolean };

/** `money: true` marks questions that need sales or order numbers (items_summary / money_summary):
 * they are left out for people who can't see orders. */
const BY_KIND: Record<OverviewKind, Example[]> = {
  service: [
    { q: "How many bookings came this week?" },
    { q: "How many hot chats came from Instagram this week?" },
    { q: "How many new customers did we get this month?" },
    { q: "Which day had the most chats this week?" },
    { q: "How many people paid this month?" },
  ],
  shop: [
    { q: "What did we sell this week?", money: true },
    { q: "Which item sold the most this month?", money: true },
    { q: "How many orders are waiting for payment?", money: true },
    { q: "How many new buyers came this month?" },
    { q: "How many chats did we get this week?" },
    { q: "How many new chats came this week?" },
  ],
  leads: [
    { q: "How many new chats came this week?" },
    { q: "How many hot chats came from Instagram this week?" },
    { q: "How many chats came from ads this month?" },
    { q: "How many site visits are booked this week?" },
    { q: "How many people paid this month?" },
  ],
};

const GENERAL: Example[] = [
  { q: "How many new chats came this week?" },
  { q: "How many hot chats came from Instagram this week?" },
  { q: "How many people paid this month?" },
  { q: "How many chats did we get today?" },
  { q: "Which source brought the most chats this month?" },
];

/** Example questions for the Ask box, picked by the kind of business (static: nothing is asked of the model).
 * Without `canSeeMoney` the sales and order questions are left out. */
export function askExamples(kind: OverviewKind | null, canSeeMoney = true): string[] {
  const list = kind ? BY_KIND[kind] : GENERAL;
  return list.filter((e) => canSeeMoney || !e.money).map((e) => e.q);
}

/** A `?q=` link runs by itself only when it is exactly one of the saved pins; anything else just fills the box. */
export function isSavedPin(q: string | null, pins: string[]): boolean {
  return !!q && pins.includes(q);
}
