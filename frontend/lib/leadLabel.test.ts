import { describe, expect, it } from "vitest";
import { leadLabel, leadSubLabel } from "./leadLabel";
import { formatPhone } from "./utils";

const PHONE = "+919999900391";
const ID = "IN.1234567890123";
const lines = (lead: Parameters<typeof leadLabel>[0]) => [leadLabel(lead), leadSubLabel(lead)];

// Prem, 2026-12-11: top = name, else @username, else phone, else the WhatsApp ID; the phone goes under it.
describe("lead name lines", () => {
  it("name, username and phone: name, then phone", () => {
    expect(lines({ name: "Lakshmi", wa_username: "lakshmi", phone: PHONE, wa_user_id: ID }))
      .toEqual(["Lakshmi", formatPhone(PHONE)]);
  });
  it("username and phone: username, then phone", () => {
    expect(lines({ wa_username: "lakshmi", phone: PHONE, wa_user_id: ID })).toEqual(["@lakshmi", formatPhone(PHONE)]);
  });
  it("only a username: username, then the WhatsApp ID", () => {
    expect(lines({ wa_username: "lakshmi", wa_user_id: ID })).toEqual(["@lakshmi", ID]);
  });
  it("name and username, no phone yet: name, then username", () => {
    expect(lines({ name: "Lakshmi", wa_username: "lakshmi", wa_user_id: ID })).toEqual(["Lakshmi", "@lakshmi"]);
  });
  it("phone and WhatsApp ID only: phone on top, the ID hidden", () => {
    expect(lines({ phone: PHONE, wa_user_id: ID })).toEqual([formatPhone(PHONE), ""]);
  });
  it("name and phone: name, then phone", () => {
    expect(lines({ name: "Lakshmi", phone: PHONE })).toEqual(["Lakshmi", formatPhone(PHONE)]);
  });
  it("only the WhatsApp ID: the ID", () => {
    expect(lines({ wa_user_id: ID })).toEqual([ID, ""]);
  });
});
