import { describe, expect, it } from "vitest";
import { ACCEPT_WAITS, emptyForm, formFromSettings, paiseToRupees, rupeesToPaise, settingsFromForm, validate } from "./shopSettingsApi";

const saved = {
  enabled: true, banner_url: null, categories: ["Sarees"], return_policy: "7 days",
  delivery_charge_paise: 6000, free_above_paise: null, arrives_min_days: 3, arrives_max_days: 5,
  cod_enabled: true, cod_charge_paise: 3000, cod_max_paise: 500000, welcome_on: "every_hi" as const,
  pickup_enabled: true, pickup_address: "14 Market Road, Madurai", accept_first: true, accept_wait_minutes: 60,
};

describe("rupee text and paise", () => {
  it("turns rupees typed into paise", () => {
    expect(rupeesToPaise("60")).toBe(6000);
    expect(rupeesToPaise("60.50")).toBe(6050);
    expect(rupeesToPaise(" 1,200 ")).toBe(120000);
  });
  it("blank means none", () => {
    expect(rupeesToPaise("")).toBeNull();
    expect(rupeesToPaise("  ")).toBeNull();
  });
  it("shows paise as rupees, empty when none", () => {
    expect(paiseToRupees(null)).toBe("");
    expect(paiseToRupees(undefined)).toBe("");
    expect(paiseToRupees(6000)).toBe("60");
    expect(paiseToRupees(6050)).toBe("60.5");
  });
});

describe("validate", () => {
  const ok = formFromSettings(saved);
  it("accepts good settings", () => expect(validate(ok)).toBeNull());
  it("asks to pick fewer days first when min is above max", () => {
    expect(validate({ ...ok, minDays: "6", maxDays: "4" })).toBe("Pick fewer days first: the earliest arrival can't be later than the latest.");
  });
  it("rejects days outside 1 to 30", () => {
    expect(validate({ ...ok, minDays: "0" })).toMatch(/days/i);
    expect(validate({ ...ok, maxDays: "31" })).toMatch(/days/i);
  });
  it("rejects a money box that is not a number", () => {
    expect(validate({ ...ok, deliveryCharge: "abc" })).toMatch(/Delivery charge/);
    expect(validate({ ...ok, codMax: "-5" })).toMatch(/Maximum order/);
  });
  it("rejects a charge above 10,000", () => {
    expect(validate({ ...ok, deliveryCharge: "10001" })).toMatch(/10,000/);
  });
});

describe("form <-> settings", () => {
  it("round-trips", () => {
    expect(settingsFromForm(formFromSettings(saved))).toEqual(saved);
  });
  it("blank free-above and COD max save as null", () => {
    const f = { ...formFromSettings(saved), freeAbove: "", codMax: "" };
    const out = settingsFromForm(f);
    expect(out.free_above_paise).toBeNull();
    expect(out.cod_max_paise).toBeNull();
  });
  it("empty form has the shop defaults", () => {
    expect(emptyForm().enabled).toBe(false);
  });
});

describe("welcome menu setting", () => {
  it("new shops send the menu on the first message only", () => expect(emptyForm().welcomeOn).toBe("first_message"));
  it("keeps the owner's choice through the form", () => {
    expect(formFromSettings(saved).welcomeOn).toBe("every_hi");
    expect(settingsFromForm(formFromSettings(saved)).welcome_on).toBe("every_hi");
  });
  it("an older saved shop without the field reads as first message", () => {
    const old: Partial<typeof saved> = { ...saved };
    delete old.welcome_on;
    expect(formFromSettings(old as typeof saved).welcomeOn).toBe("first_message");
  });
});

describe("pickup and accepting orders", () => {
  it("round-trips pickup and the accept wait", () => {
    const back = settingsFromForm(formFromSettings(saved));
    expect([back.pickup_enabled, back.pickup_address, back.accept_first, back.accept_wait_minutes])
      .toEqual([true, "14 Market Road, Madurai", true, 60]);
  });
  it("starts with pickup and accepting off and a two-hour wait", () => {
    const f = emptyForm();
    expect([f.pickupEnabled, f.pickupAddress, f.acceptFirst, f.acceptWaitMinutes]).toEqual([false, "", false, 120]);
  });
  it("pickup needs an address", () => {
    const f = { ...formFromSettings(saved), pickupAddress: "  " };
    expect(validate(f)).toMatch(/pickup address/i);
  });
  it("a wait the page doesn't offer falls back to two hours", () => {
    expect(formFromSettings({ ...saved, accept_wait_minutes: 7 }).acceptWaitMinutes).toBe(120);
    expect(formFromSettings({ ...saved, accept_wait_minutes: 1440 }).acceptWaitMinutes).toBe(120);
    expect(ACCEPT_WAITS.map((w) => w.minutes).at(-1)).toBe(720);
  });
});
