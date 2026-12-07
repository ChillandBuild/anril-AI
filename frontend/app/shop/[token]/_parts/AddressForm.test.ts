import { describe, expect, it } from "vitest";
import { applyPincodeFill, emptyAddress } from "./AddressForm";

const CHENNAI = { city: "Chennai", state: "Tamil Nadu" };
const MUMBAI = { city: "Mumbai", state: "Maharashtra" };

describe("applyPincodeFill", () => {
  it("fills empty city and state from the first lookup", () => {
    const out = applyPincodeFill({ ...emptyAddress("Ann"), pincode: "600001" }, { city: "", state: "" }, CHENNAI);
    expect(out.next).toMatchObject(CHENNAI);
    expect(out.filled).toEqual(CHENNAI);
  });

  it("replaces what the last lookup filled when the pincode changes", () => {
    const first = applyPincodeFill({ ...emptyAddress(), pincode: "600001" }, { city: "", state: "" }, CHENNAI);
    const second = applyPincodeFill({ ...first.next, pincode: "400001" }, first.filled, MUMBAI);
    expect(second.next).toMatchObject(MUMBAI);
    expect(second.filled).toEqual(MUMBAI);
  });

  it("clears the old auto-filled city and state when the new pincode finds nothing", () => {
    const first = applyPincodeFill({ ...emptyAddress(), pincode: "600001" }, { city: "", state: "" }, CHENNAI);
    const second = applyPincodeFill({ ...first.next, pincode: "999999" }, first.filled, { city: null, state: null });
    expect(second.next.city).toBe("");
    expect(second.next.state).toBe("");
  });

  it("keeps what the customer typed by hand", () => {
    const first = applyPincodeFill({ ...emptyAddress(), pincode: "600001" }, { city: "", state: "" }, CHENNAI);
    const typed = { ...first.next, city: "Tambaram", pincode: "400001" };   // edited the city after the fill
    const second = applyPincodeFill(typed, first.filled, MUMBAI);
    expect(second.next.city).toBe("Tambaram");
    expect(second.next.state).toBe("Maharashtra");   // the state was still the auto-filled one
  });

  it("never overwrites a city typed before any lookup", () => {
    const out = applyPincodeFill({ ...emptyAddress(), city: "Ooty", pincode: "643001" }, { city: "", state: "" }, CHENNAI);
    expect(out.next.city).toBe("Ooty");
    expect(out.next.state).toBe("Tamil Nadu");
  });
});
