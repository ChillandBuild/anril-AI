import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { CONFIG_TABS, checklistRows, configTabFromUrl, tabForBrainRow, unsavedFields, type ChecklistInput, type Drafts } from "./setup";

const NO_DRAFTS: Drafts = { gemini: "", jina: "", astro_bridge_url: "", astro_bridge_api_key: "", idleClose: null };

describe("configuration tabs", () => {
  it("every old card title sits in exactly one tab file", () => {
    const files = ["channels", "ai-behaviour", "business-rules", "integrations"]
      .map((f) => readFileSync(path.resolve(__dirname, `${f}.tsx`), "utf8"));
    const cards = [
      "Calling Provider", "Messaging Channels", "AI Auto-Reply", "AI Voice Replies", "AI Media Recommendations",
      "Knowledge Search Mode", "Reply Language", "Unpaid Deals", "AI Integrations", "Partner integration", "Custom Feature Flags",
    ];
    for (const card of cards) {
      const found = files.filter((src) => new RegExp(`<h3[^>]*>\\s*<[A-Z]\\w+[^>]*/>\\s*${card}\\s`).test(src)).length;
      expect(found, card).toBe(1);
    }
    for (const panel of ["<SmsConnectionPanel", "<BulkCallsView", "<PartnerSecretBox", "product description (read-only)"]) {
      expect(files.filter((src) => src.includes(panel)).length, panel).toBe(1);
    }
  });

  it("opens the tab named in the address, else Channels", () => {
    expect(CONFIG_TABS.map((t) => t.id)).toEqual(["channels", "ai", "rules", "integrations"]);
    expect(configTabFromUrl("ai")).toBe("ai");
    expect(configTabFromUrl("nope")).toBe("channels");
    expect(configTabFromUrl(null)).toBe("channels");
  });

  it("a row on the Anril Brain page opens the tab that edits it", () => {
    expect(tabForBrainRow("key_jina")).toBe("integrations");
    expect(tabForBrainRow("reply_model")).toBe("integrations");
    expect(tabForBrainRow("language_mode")).toBe("ai");
    expect(tabForBrainRow("retrieval_mode")).toBe("ai");
  });
});

describe("unsaved typed boxes", () => {
  it("is empty when nothing was typed, or only spaces", () => {
    expect(unsavedFields(NO_DRAFTS, 30)).toEqual([]);
    expect(unsavedFields({ ...NO_DRAFTS, gemini: "   " }, 30)).toEqual([]);
  });

  it("names each box that was typed in", () => {
    expect(unsavedFields({ ...NO_DRAFTS, gemini: "k", astro_bridge_url: "https://x" }, 30).map((f) => f.id)).toEqual(["gemini", "astro_bridge_url"]);
  });

  it("idle days count only when different from the saved number", () => {
    expect(unsavedFields({ ...NO_DRAFTS, idleClose: "30" }, 30)).toEqual([]);
    expect(unsavedFields({ ...NO_DRAFTS, idleClose: "45" }, 30).map((f) => f.id)).toEqual(["idleClose"]);
    expect(unsavedFields({ ...NO_DRAFTS, idleClose: "" }, 30).map((f) => f.id)).toEqual(["idleClose"]);
  });
});

describe("setup checklist", () => {
  const READY: ChecklistInput = {
    credentials: { whatsapp: "configured", telecalling: "configured", ai_gemini: "configured" },
    aiReplyOn: true, smsConnected: false,
    telecallingOn: true, callingProvider: "telecmi",
    knowledgeState: "active", teamCount: 2,
  };
  const row = (input: ChecklistInput, id: string) => checklistRows(input).find((r) => r.id === id)!;

  it("a fully set up client has every row done", () => {
    expect(checklistRows(READY).map((r) => [r.id, r.state])).toEqual([
      ["channel", "done"], ["calling", "done"], ["ai", "done"], ["knowledge", "done"], ["team", "done"],
    ]);
  });

  it("a new client has nothing connected", () => {
    const input: ChecklistInput = { ...READY, credentials: {}, knowledgeState: "unused", teamCount: 0 };
    expect(checklistRows(input).map((r) => r.state)).toEqual(["todo", "todo", "todo", "todo", "todo"]);
  });

  it("any one channel is enough, and an SMS-only client counts as connected", () => {
    expect(row({ ...READY, credentials: { telegram: "configured" } }, "channel").state).toBe("done");
    expect(row({ ...READY, credentials: { whatsapp: "incomplete" } }, "channel").state).toBe("todo");
    expect(row({ ...READY, credentials: {}, smsConnected: true }, "channel").state).toBe("done");
    expect(row({ ...READY, credentials: {}, smsConnected: null }, "channel").state).toBe("unknown");
  });

  it("calling is skipped when the client has no telecalling, and SIM needs no cloud keys", () => {
    expect(row({ ...READY, telecallingOn: false, credentials: {} }, "calling").state).toBe("skip");
    expect(row({ ...READY, callingProvider: "sim_basic", credentials: {} }, "calling").state).toBe("done");
  });

  it("AI reply switched on without a Gemini key is not done, and points to the key", () => {
    const noKey = row({ ...READY, credentials: { whatsapp: "configured" } }, "ai");
    expect([noKey.state, noKey.target]).toEqual(["todo", "integrations"]);
    const off = row({ ...READY, aiReplyOn: false }, "ai");
    expect([off.state, off.target]).toEqual(["todo", "ai"]);
  });

  it("says unknown, never not-done, when a status could not be read", () => {
    expect(row({ ...READY, knowledgeState: null }, "knowledge").state).toBe("unknown");
    expect(row({ ...READY, knowledgeState: "unchecked" }, "knowledge").state).toBe("unknown");
    expect(row({ ...READY, teamCount: null }, "team").state).toBe("unknown");
    expect(row({ ...READY, knowledgeState: "off" }, "knowledge").state).toBe("skip");
  });
});
