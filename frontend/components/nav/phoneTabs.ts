import type { NavAccess } from "./navSections";

export type TabKey = "today" | "chats" | "bookings" | "customers" | "orders" | "calls" | "more" | "subscription";

/**
 * The phone bottom bar: Today, Chats, Bookings, Orders, More. It has to suit any business, so a
 * slot with nothing behind it gives way: no bookings set up -> Customers in its place; no orders
 * -> Calls, else Customers. A tab shows only when the person may open its page (same rules as the
 * sidebar), the bar never repeats a tab, and never leaves a blank slot.
 */
export function phoneTabs(a: NavAccess): TabKey[] {
  if (!a.isSubscribed) return ["today", "subscription"];

  const chatsOn = a.messagingOn && a.canAny(["conversations.view", "conversations.reply"]);
  // Unknown (null/unset) counts as on, so a failed read never hides Bookings from a business that has them.
  const bookingsOn = a.canAny(["bookings.view", "bookings.manage"]) && a.hasBookingServices !== false;
  const ordersOn = a.canAny(["deals.view", "deals.manage"]);
  const callsOn = a.telecallingVisible && a.telecallingPages.includes("/dashboard/telecalling");
  const customersOn = a.messagingOn && a.can("leads.view");

  const tabs: TabKey[] = ["today"];
  const add = (key: TabKey, on: boolean) => {
    if (on && !tabs.includes(key)) tabs.push(key);
  };
  add("chats", chatsOn);
  if (bookingsOn) add("bookings", true);
  else add("customers", customersOn);
  if (ordersOn) add("orders", true);
  else if (callsOn) add("calls", true);
  else add("customers", customersOn);
  tabs.push("more");
  return tabs;
}
