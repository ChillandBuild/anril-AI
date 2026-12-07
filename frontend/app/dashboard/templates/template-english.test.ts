import { describe, expect, it } from "vitest";
import { englishBlockers, englishName, lengthBlockers, liveEnglish, originalChanged } from "./template-english";

describe("englishName", () => {
  it("adds _en", () => expect(englishName("foo")).toBe("foo_en"));
  it("cleans the name the way the builder does", () => expect(englishName("Diwali Offer!")).toBe("diwali_offer_en"));
  it("is empty while the name is empty", () => expect(englishName("  ")).toBe(""));
  it("stays inside 512 characters", () => {
    const out = englishName("a".repeat(600));
    expect(out.length).toBe(512);
    expect(out.endsWith("_en")).toBe(true);
  });
});

describe("lengthBlockers", () => {
  const ids = { header: "h", body: "b", footer: "f", button: (i: number) => `btn${i}` };
  it("passes short text", () => {
    expect(lengthBlockers({ header: "Hi", body: "Hello", footer: "Bye", buttons: [{ text: "Ok" }] }, ids)).toEqual([]);
  });
  it("flags a header or footer over 60 and a button over 25", () => {
    const out = lengthBlockers({ header: "h".repeat(61), body: "b", footer: "f".repeat(61), buttons: [{ text: "x" }, { text: "y".repeat(26) }] }, ids);
    expect(out.map((b) => b.fieldId)).toEqual(["h", "f", "btn1"]);
  });
  it("flags a body over 1,024", () => {
    expect(lengthBlockers({ body: "b".repeat(1025), footer: "", buttons: [] }, ids).map((b) => b.fieldId)).toEqual(["b"]);
  });
});

describe("englishBlockers", () => {
  const draft = (o = {}) => ({ header: "", body: "Hello {{1}} welcome", footer: "", buttons: [], bodySamples: { 1: "Ravi" }, headerSample: "", ...o });
  it("is clear for a good draft", () => expect(englishBlockers(draft(), false)).toEqual([]));
  it("asks for a sample after translation", () => {
    expect(englishBlockers(draft({ bodySamples: {} }), false).map((b) => b.fieldId)).toEqual(["template-body-en-sample-1"]);
  });
  it("flags a translated header over 60", () => {
    expect(englishBlockers(draft({ header: "h".repeat(70) }), true).map((b) => b.fieldId)).toEqual(["template-header-en"]);
  });
  it("renames button field ids and keeps only label problems", () => {
    const out = englishBlockers(draft({ buttons: [{ type: "URL", text: "", url: "https://x.com" }] }), false);
    expect(out.map((b) => b.fieldId)).toEqual(["en-btn-label-0"]);
  });
});

describe("liveEnglish", () => {
  const snap = { header: "", body: "b", footer: "", buttonCount: 1, bodySamples: { 1: "Ravi" }, headerSample: "" };
  const en = { header: "", body: "Hello {{1}} hi", footer: "", buttons: [{ type: "URL" as const, text: "Order", url: "https://old.com" }], bodySamples: { 1: "Ravi" }, headerSample: "" };
  it("takes link and type from the live original, label from English", () => {
    const out = liveEnglish(en, snap, { buttons: [{ type: "URL", text: "ஆர்டர்", url: "https://new.com" }], bodySamples: { 1: "Ravi" }, headerSample: "" });
    expect(out.buttons).toEqual([{ type: "URL", text: "Order", url: "https://new.com" }]);
  });
  it("follows the original's sample unless English was edited", () => {
    const live = { buttons: [], bodySamples: { 1: "Kumar" }, headerSample: "" };
    expect(liveEnglish(en, snap, live).bodySamples[1]).toBe("Kumar");
    expect(liveEnglish({ ...en, bodySamples: { 1: "Sam" } }, snap, live).bodySamples[1]).toBe("Sam");
  });
  it("notices when the original changed", () => {
    expect(originalChanged(snap, { header: "", body: "b", footer: "", buttonCount: 1 })).toBe(false);
    expect(originalChanged(snap, { header: "", body: "b2", footer: "", buttonCount: 1 })).toBe(true);
    expect(originalChanged(snap, { header: "", body: "b", footer: "", buttonCount: 2 })).toBe(true);
  });
});
