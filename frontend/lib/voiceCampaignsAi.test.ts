import { describe, expect, it } from "vitest";
import {
  AI_PAUSED_TEXT,
  aiCreateFields,
  estimateAiMinutes,
  aiProblem,
  buildAiSettings,
  defaultAiChoices,
  estimateAiLineInr,
  handoverText,
  meterTiles,
  needsRecording,
  parseMinutes,
  secondsText,
  stopReasonNote,
  usesAi,
  type AiChoices,
  type AiContext,
  type AiMeter,
} from "./voiceCampaignsAi";

const ctx: AiContext = { hasGeminiKey: true, secondAgent: false, telecallersWithMobile: 2, recordingId: "" };
const filled = (over: Partial<AiChoices> = {}): AiChoices => ({
  ...defaultAiChoices(),
  mode: "ai",
  goal: "Pongal offer: 20% off reports till 15 Jan",
  interestedRule: "wants the offer or a call back",
  ...over,
});

describe("parseMinutes", () => {
  it("reads whole minutes from 1 to 15", () => {
    expect(parseMinutes("5")).toBe(5);
    expect(parseMinutes(" 15 ")).toBe(15);
    expect(parseMinutes("1")).toBe(1);
  });
  it("refuses empty, zero, too long, decimals and words", () => {
    for (const t of ["", "0", "16", "2.5", "five", "-3", "007x"]) expect(parseMinutes(t)).toBeNull();
  });
});

describe("buildAiSettings", () => {
  it("trims the text and turns minutes into seconds", () => {
    const s = buildAiSettings(filled({ goal: "  Pongal offer  ", interestedRule: " wants it ", minutes: "2", handover: "blind", onAiDown: "telecaller" }));
    expect(s).toEqual({ goal: "Pongal offer", interested_rule: "wants it", handover: "blind", on_ai_down: "telecaller", max_seconds: 120 });
  });
  it("sends pause as the AI-down choice when the AI does not start the call", () => {
    expect(buildAiSettings(filled({ mode: "recording", onAiDown: "telecaller" })).on_ai_down).toBe("pause");
  });
});

describe("needsRecording and usesAi", () => {
  it("a recording campaign needs a recording; an AI one only when it plays it if the AI is down", () => {
    expect(needsRecording(filled({ mode: "recording" }))).toBe(true);
    expect(needsRecording(filled({ mode: "ai", onAiDown: "pause" }))).toBe(false);
    expect(needsRecording(filled({ mode: "ai", onAiDown: "recording" }))).toBe(true);
  });
  it("the AI is used when it starts the call or a press of 1 goes to it", () => {
    expect(usesAi(filled({ mode: "ai" }), "callback")).toBe(true);
    expect(usesAi(filled({ mode: "recording" }), "ai")).toBe(true);
    expect(usesAi(filled({ mode: "recording" }), "connect")).toBe(false);
  });
});

describe("aiProblem", () => {
  it("is null when the AI is not used, even with empty fields", () => {
    expect(aiProblem(defaultAiChoices(), "callback", ctx)).toBeNull();
  });
  it("asks for the Gemini key first", () => {
    expect(aiProblem(filled(), "callback", { ...ctx, hasGeminiKey: false })).toMatch(/Gemini key/);
  });
  it("asks for the goal and the interested rule", () => {
    expect(aiProblem(filled({ goal: "  " }), "callback", ctx)).toMatch(/goal/);
    expect(aiProblem(filled({ interestedRule: "" }), "callback", ctx)).toMatch(/counts as interested/);
  });
  it("refuses a goal or rule over 300 letters and a length outside 1 to 15", () => {
    expect(aiProblem(filled({ goal: "a".repeat(301) }), "callback", ctx)).toMatch(/300/);
    expect(aiProblem(filled({ interestedRule: "a".repeat(301) }), "callback", ctx)).toMatch(/300/);
    expect(aiProblem(filled({ minutes: "30" }), "callback", ctx)).toMatch(/1 to 15/);
  });
  it("checks what the AI-down choice needs", () => {
    expect(aiProblem(filled({ onAiDown: "recording" }), "callback", ctx)).toMatch(/Pick a recording/);
    expect(aiProblem(filled({ onAiDown: "recording" }), "callback", { ...ctx, recordingId: "r1" })).toBeNull();
    expect(aiProblem(filled({ onAiDown: "telecaller" }), "callback", { ...ctx, telecallersWithMobile: 0 })).toMatch(/mobile number/);
    expect(aiProblem(filled({ onAiDown: "second_agent" }), "callback", ctx)).toMatch(/backup Anril AI/);
    expect(aiProblem(filled({ onAiDown: "second_agent" }), "callback", { ...ctx, secondAgent: true })).toBeNull();
  });
  it("a press of 1 that goes to the AI needs the fields but not the AI-down choice", () => {
    const c = filled({ mode: "recording", onAiDown: "telecaller" });
    expect(aiProblem(c, "ai", { ...ctx, telecallersWithMobile: 0 })).toBeNull();
    expect(aiProblem({ ...c, goal: "" }, "ai", ctx)).toMatch(/goal/);
  });
});

describe("aiCreateFields", () => {
  it("an AI campaign sends mode and settings, and no recording unless it is the fallback", () => {
    const f = aiCreateFields(filled(), "callback");
    expect(f.mode).toBe("ai");
    expect(f.ai_settings?.max_seconds).toBe(300);
    expect("recording_id" in f && f.recording_id === undefined).toBe(true);
    expect("recording_id" in aiCreateFields(filled({ onAiDown: "recording" }), "callback")).toBe(false);
  });
  it("a plain recording campaign sends no AI settings", () => {
    expect(aiCreateFields(defaultAiChoices(), "connect")).toEqual({ mode: "recording" });
  });
  it("a recording campaign that sends press 1 to the AI sends the settings", () => {
    const f = aiCreateFields(filled({ mode: "recording" }), "ai");
    expect(f.mode).toBe("recording");
    expect(f.ai_settings?.goal).toMatch(/Pongal/);
  });
});

describe("estimateAiLineInr", () => {
  it("is people times the longest call times the rate, rounded up", () => {
    expect(estimateAiLineInr(100, 5, 0.39)).toBe(195);
    expect(estimateAiLineInr(3, 1, 0.39)).toBe(2);
    expect(estimateAiLineInr(0, 5, 0.39)).toBe(0);
  });
});

describe("words for results", () => {
  it("names every stop reason and says nothing for the others", () => {
    expect(stopReasonNote("ai_monthly_cap")).toMatch(/AI minutes/);
    expect(stopReasonNote("ai_switched_off")).toMatch(/Anril AI was switched off/);
    expect(stopReasonNote("monthly_cap")).toMatch(/call limit/);
    expect(stopReasonNote("client")).toBeNull();
    expect(stopReasonNote(null)).toBeNull();
    expect(AI_PAUSED_TEXT).toMatch(/retry each minute/);
  });
  it("describes each handover", () => {
    expect(handoverText("warm")).toMatch(/briefing/);
    expect(handoverText("blind")).toMatch(/straight away/);
    expect(handoverText("none_free")).toMatch(/No telecaller/);
    expect(handoverText("missed")).toMatch(/did not pick up/);
    expect(handoverText("failed")).toMatch(/failed/);
    expect(handoverText(null)).toBeNull();
  });
  it("shows reply times in seconds", () => {
    expect(secondsText(900)).toBe("0.9 s");
    expect(secondsText(null)).toBe("-");
  });
  it("lists every tile, with a dash for a reply time nobody measured", () => {
    const m: AiMeter = {
      calls: 40, minutes: 62, provider_rupees: 49.5, line_rupees: 31.2,
      outcomes: { interested: 9, not_interested: 20, handed_over: 5, order_notes: 2, failed: 1 },
      quality: { reply_ms_avg: null, reply_ms_max: 2400, interruptions: 3, cut_off: 1 },
    };
    const tiles = Object.fromEntries(meterTiles(m, (n) => `Rs ${n}`));
    expect(Object.keys(tiles)).toHaveLength(13);
    expect(tiles["Line cost"]).toBe("Rs 31.2");
    expect(tiles["Average reply time"]).toBe("-");
    expect(tiles["Slowest reply"]).toBe("2.4 s");
    expect(tiles["Hung up mid-sentence"]).toBe("1");
  });
});

describe("estimateAiMinutes", () => {
  it("is the worst case: every call runs to its max length", () => {
    expect(estimateAiMinutes(118, 5, 4)).toBe(148);
    expect(estimateAiMinutes(1, 1, 4)).toBe(1);
    expect(estimateAiMinutes(0, 5, 4)).toBe(0);
  });
});

