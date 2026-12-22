import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { NextVisitBooking } from "@/lib/bookingsApi";

const auth = vi.hoisted(() => ({ role: "caller", permissions: [] as string[], loading: false }));
const swr = vi.hoisted(() => ({ data: {} as Record<string, unknown> }));
vi.mock("@/app/dashboard/contexts/AuthRoleContext", () => ({ useAuthRole: () => auth }));
vi.mock("swr", () => ({
  default: (key: unknown) => ({ data: key === null ? undefined : swr.data[Array.isArray(key) ? key[0] : (key as string)], mutate: () => undefined }),
}));

import { NextVisit, OrderNextVisit } from "./NextVisit";

const booking: NextVisitBooking = {
  booking_id: "b1", status: "came", service_id: "s1", resource_id: "r1", lead_id: "l1", phone: "+919876543210",
  customer_name: "Asha", next_visit: null,
};
const show = (b: Partial<NextVisitBooking> = {}) =>
  renderToStaticMarkup(<NextVisit booking={{ ...booking, ...b }} onChanged={() => undefined} />);

beforeEach(() => {
  auth.permissions = ["bookings.manage"];
  swr.data = { "bookings/setup": { services: [], resources: [], my_resource_id: null } };
});

describe("NextVisit", () => {
  it("offers a time or just a date after Came", () => {
    const html = show();
    expect(html).toContain("Pick a time");
    expect(html).toContain("Just a date");
    expect(show({ status: "booked" })).toBe("");
  });
  it("only the person on that column or a manager sees it, and only managers can book a time", () => {
    auth.permissions = ["bookings.view"];
    expect(show()).toBe("");
    swr.data["bookings/setup"] = { services: [], resources: [], my_resource_id: "r1" };
    expect(show()).toContain("Just a date");
    expect(show()).not.toContain("Pick a time");
  });
  it("shows what is saved, with Change and Remove, and who reminds them", () => {
    const day = show({ next_visit: { date: "2027-01-12", start_at: null, booking_id: null, text: "Tue 12 Jan" } });
    for (const words of ["Tue 12 Jan", "Change", "Remove", "Shows on the bill"]) expect(day).toContain(words);
    expect(day).not.toContain("/dashboard/journeys");
    auth.permissions = ["bookings.manage", "journeys.view"];
    expect(show({ next_visit: { date: "2027-01-12", start_at: null, booking_id: null, text: "Tue 12 Jan" } })).toContain("/dashboard/journeys");
    expect(show({ next_visit: { date: "2027-01-12", start_at: "x", booking_id: "b2", text: "Tue 12 Jan, 11:00 AM" } }))
      .toContain("They get the usual booking reminder.");
  });
});

describe("OrderNextVisit", () => {
  const order = () => renderToStaticMarkup(<OrderNextVisit orderId="d1" />);
  it("shows only on a booking's order, once they came, to people who can open Bookings", () => {
    expect(order()).toBe("");
    swr.data["bookings/by-order"] = null;
    expect(order()).toBe("");
    swr.data["bookings/by-order"] = { ...booking, status: "booked" };
    expect(order()).toBe("");
    swr.data["bookings/by-order"] = booking;
    expect(order()).toContain("Next visit");
    auth.permissions = ["deals.view"];
    expect(order()).toBe("");
  });
});
