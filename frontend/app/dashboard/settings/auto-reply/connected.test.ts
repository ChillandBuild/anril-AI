import { describe, expect, it } from "vitest";
import { countOffRows, switchState } from "./connected";

const telegram = { key: "telegram", label: "Telegram", group: "channel" as const, hint: "", ai: true, template: false, connected: false };
const whatsapp = { ...telegram, key: "whatsapp", label: "WhatsApp", connected: true };
const indiamart = { ...telegram, key: "indiamart", label: "IndiaMART", group: "lead" as const, template: true };

describe("auto-reply rows that aren't connected", () => {
  it("renders an unconnected row's switch off and disabled, whatever was stored", () => {
    expect(switchState({}, telegram, "ai", true)).toEqual({ on: false, disabled: true });
    expect(switchState({ telegram: { ai: true } }, telegram, "ai", true)).toEqual({ on: false, disabled: true });
  });

  it("leaves a connected row to its stored flag and its master", () => {
    expect(switchState({}, whatsapp, "ai", true)).toEqual({ on: true, disabled: false });
    expect(switchState({ whatsapp: { ai: false } }, whatsapp, "ai", true)).toEqual({ on: false, disabled: false });
    expect(switchState({}, whatsapp, "ai", false).disabled).toBe(true);
  });

  it("does not count unconnected rows as switched off", () => {
    expect(countOffRows([telegram, indiamart, whatsapp], { whatsapp: { ai: false } })).toBe(1);
    expect(countOffRows([telegram, indiamart], { telegram: { ai: false } })).toBe(0);
  });
});
