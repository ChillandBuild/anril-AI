import { describe, expect, it } from "vitest";
import { canClaim } from "./claimRule";

const DUE = "2026-12-02T10:00:00+05:30";
const at = (min: number) => new Date(new Date(DUE).getTime() + min * 60_000);

describe("canClaim (the Claim button on Scheduled calls)", () => {
  it("an unowned call-back (Ravi pressed 1, nobody given it) is claimable the moment it is due", () => {
    expect(canClaim({ assignedTo: null, scheduledFor: DUE, callerId: "kumar" }, at(0))).toBe(true);
  });

  it("an unowned call-back booked for later is not claimable early", () => {
    expect(canClaim({ assignedTo: null, scheduledFor: DUE, callerId: "kumar" }, at(-1))).toBe(false);
  });

  it("someone else's call-back waits 15 minutes past its time", () => {
    expect(canClaim({ assignedTo: "lakshmi", scheduledFor: DUE, callerId: "kumar" }, at(14))).toBe(false);
    expect(canClaim({ assignedTo: "lakshmi", scheduledFor: DUE, callerId: "kumar" }, at(15))).toBe(true);
  });

  it("never for your own call-back, or without a telecaller profile", () => {
    expect(canClaim({ assignedTo: "kumar", scheduledFor: DUE, callerId: "kumar" }, at(60))).toBe(false);
    expect(canClaim({ assignedTo: null, scheduledFor: DUE, callerId: null }, at(60))).toBe(false);
  });
});
