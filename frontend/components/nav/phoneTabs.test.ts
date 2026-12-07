import { describe, expect, it } from "vitest";
import type { NavAccess } from "./navSections";
import { phoneTabs } from "./phoneTabs";

function access(perms: string[], over: Partial<NavAccess> = {}): NavAccess {
  return {
    isSubscribed: true, messagingOn: true, inboundOn: true, outboundOn: true, smsOn: false,
    canServices: false, canSettings: false, brainGate: false,
    telecallingVisible: false, telecallingPages: [],
    can: (p) => perms.includes(p),
    canAny: (ps) => ps.some((p) => perms.includes(p)),
    ...over,
  };
}

const CHAT = "conversations.view";

describe("phoneTabs", () => {
  it("shop with orders and no bookings: Customers takes the Bookings slot", () => {
    const a = access([CHAT, "leads.view", "deals.view"], { hasBookingServices: false });
    expect(phoneTabs(a)).toEqual(["today", "chats", "customers", "orders", "more"]);
  });

  it("salon with bookings, no orders, calls on", () => {
    const a = access([CHAT, "leads.view", "bookings.view"], {
      hasBookingServices: true, telecallingVisible: true, telecallingPages: ["/dashboard/telecalling"],
    });
    expect(phoneTabs(a)).toEqual(["today", "chats", "bookings", "calls", "more"]);
  });

  it("bookings permission without any service set up falls back to Customers", () => {
    const a = access([CHAT, "leads.view", "bookings.view", "deals.view"], { hasBookingServices: false });
    expect(phoneTabs(a)).toEqual(["today", "chats", "customers", "orders", "more"]);
  });

  it("unknown booking services (failed read) keeps Bookings", () => {
    const a = access([CHAT, "bookings.view", "deals.view"], { hasBookingServices: undefined });
    expect(phoneTabs(a)).toEqual(["today", "chats", "bookings", "orders", "more"]);
  });

  it("nothing but customers: four tabs, no duplicate, no blank", () => {
    const a = access([CHAT, "leads.view"]);
    expect(phoneTabs(a)).toEqual(["today", "chats", "customers", "more"]);
  });

  it("bookings with no orders or calls puts Customers in the last slot", () => {
    const a = access([CHAT, "leads.view", "bookings.manage"]);
    expect(phoneTabs(a)).toEqual(["today", "chats", "bookings", "customers", "more"]);
  });

  it("never repeats a tab", () => {
    for (const perms of [[], [CHAT], ["leads.view"], [CHAT, "leads.view", "deals.view", "bookings.view"]]) {
      const tabs = phoneTabs(access(perms));
      expect(new Set(tabs).size).toBe(tabs.length);
      expect(tabs[0]).toBe("today");
      expect(tabs[tabs.length - 1]).toBe("more");
    }
  });

  it("unsubscribed is unchanged: Today and Subscription", () => {
    expect(phoneTabs(access([CHAT, "leads.view"], { isSubscribed: false }))).toEqual(["today", "subscription"]);
  });
});
