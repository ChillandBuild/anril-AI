import { describe, expect, it } from "vitest";
import { defaultFollowUpName, followUpHrefWithStops, stopFlagsFromTicks, stopFlagsFromParam } from "./followUpStops";

describe("stopFlagsFromTicks", () => {
  it("maps the two optional ticks to the step flags", () => {
    expect(stopFlagsFromTicks({ booked: true, lost: false })).toEqual({ stop_on_booked: true, stop_on_lost: false });
    expect(stopFlagsFromTicks({ booked: false, lost: true })).toEqual({ stop_on_booked: false, stop_on_lost: true });
    expect(stopFlagsFromTicks({ booked: false, lost: false })).toEqual({ stop_on_booked: false, stop_on_lost: false });
  });
});

describe("stops in the link", () => {
  it("adds nothing when neither is ticked", () => {
    expect(followUpHrefWithStops("/dashboard/leads?tab=follow-ups&group=g1", { booked: false, lost: false })).toBe(
      "/dashboard/leads?tab=follow-ups&group=g1",
    );
  });
  it("adds &stops=booked,lost", () => {
    expect(followUpHrefWithStops("/x?group=g1", { booked: true, lost: true })).toBe("/x?group=g1&stops=booked,lost");
    expect(followUpHrefWithStops("/x?group=g1", { booked: false, lost: true })).toBe("/x?group=g1&stops=lost");
  });
  it("reads it back; no param means both false", () => {
    expect(stopFlagsFromParam("booked,lost")).toEqual({ stop_on_booked: true, stop_on_lost: true });
    expect(stopFlagsFromParam("lost")).toEqual({ stop_on_booked: false, stop_on_lost: true });
    expect(stopFlagsFromParam(null)).toEqual({ stop_on_booked: false, stop_on_lost: false });
    expect(stopFlagsFromParam("junk")).toEqual({ stop_on_booked: false, stop_on_lost: false });
  });
});

describe("defaultFollowUpName", () => {
  it("is Picked people with the India date", () => {
    expect(defaultFollowUpName(new Date("2026-11-28T10:00:00Z"))).toBe("Picked people · 28 Nov");
  });
});
