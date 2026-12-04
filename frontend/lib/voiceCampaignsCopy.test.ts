import { describe, expect, it } from "vitest";
import { batchLabel, batchLine, batchShort, copyNote, wizardFromCampaign } from "./voiceCampaignsCopy";
import type { CampaignSummary, VoiceBatch, VoiceRecording } from "./voiceCampaigns";

const summary = (over: Partial<CampaignSummary> = {}): CampaignSummary => ({
  id: "c1",
  name: "New year offer",
  status: "done",
  stop_reason: null,
  total_count: 1200,
  audio_seconds: 7,
  caller_id: "917948568665",
  created_at: "2026-12-02T04:30:00Z",
  started_at: null,
  finished_at: null,
  counts: { queued: 0, dialing: 0, interested: 85, not_interested: 505, no_answer: 610, cancelled: 0 },
  ...over,
});

const rec = (id: string): VoiceRecording => ({
  id, name: "anril", audio_url: "https://x/a.wav", audio_seconds: 7, file_name: "a.wav",
  created_at: "2026-12-02T04:30:00Z", used_count: 1,
});

describe("wizardFromCampaign", () => {
  it("copies every setting but the name and the people", () => {
    const c = wizardFromCampaign(summary({
      recording_id: "r1",
      key_actions: { "9": "stop", "2": "callback" },
      on_interested: "connect",
      interested_assign: "auto",
      mode: "ai",
      ai_settings: { goal: "Pongal offer", interested_rule: "", handover: "blind", on_ai_down: "recording", max_seconds: 300 },
    }), [rec("r1")]);
    expect(c.from).toEqual({ id: "c1", name: "New year offer" });
    expect(c.recordingId).toBe("r1");
    expect(c.recordingGone).toBe(false);
    expect(c.keyRows).toEqual([{ key: "2", action: "callback" }, { key: "9", action: "stop" }]);
    expect(c.onInterested).toBe("connect");
    expect(c.interestedAssign).toBe("auto");
    expect(c.ai.mode).toBe("ai");
    expect(c.ai.minutes).toBe("5");
    expect(c.ai.handover).toBe("blind");
    expect(c.ai.goal).toBe("Pongal offer");
    expect(c.ai.onAiDown).toBe("recording");
  });

  it("an old campaign without a saved recording asks for one", () => {
    const c = wizardFromCampaign(summary({ recording_id: null }), [rec("r1")]);
    expect(c.recordingId).toBeNull();
    expect(c.recordingGone).toBe(true);
  });

  it("a recording deleted since asks for one", () => {
    const c = wizardFromCampaign(summary({ recording_id: "r9" }), [rec("r1")]);
    expect(c.recordingId).toBeNull();
    expect(c.recordingGone).toBe(true);
  });

  it("fields an older backend leaves out get today's defaults", () => {
    const c = wizardFromCampaign(summary(), []);
    expect(c.onInterested).toBe("callback");
    expect(c.interestedAssign).toBe("shared");
    expect(c.ai.mode).toBe("recording");
    expect(c.keyRows).toEqual([]);
  });
});

describe("copyNote", () => {
  it("says what was copied, in plain words", () => {
    const c = summary({ recording_id: "r1", key_actions: { "9": "stop", "2": "callback" }, on_interested: "callback", interested_assign: "auto" });
    expect(copyNote(c, wizardFromCampaign(c, [rec("r1")]), [rec("r1")])).toBe(
      "Copied from New year offer: recording anril, pressing 1 → call-back list, keys 2 = call back, 9 = stop, "
      + "pressed-1 people → Given to a free telecaller. You can change any of these in the next steps. "
      + "Its results stay with New year offer.",
    );
  });
  it("a deleted recording and no keys", () => {
    const c = summary({ recording_id: "r9", on_interested: "connect" });
    expect(copyNote(c, wizardFromCampaign(c, []), [])).toBe(
      "Copied from New year offer: recording deleted (pick a new one), pressing 1 → ring a free telecaller, keys none, "
      + "pressed-1 people → Shared list. You can change any of these in the next steps. Its results stay with New year offer.",
    );
  });
  it("an AI campaign has no recording or keys to copy", () => {
    const c = summary({ mode: "ai", on_interested: "callback" });
    expect(copyNote(c, wizardFromCampaign(c, []), [])).toBe(
      "Copied from New year offer: the AI agent starts the call, pressing 1 → call-back list, "
      + "pressed-1 people → Shared list. You can change any of these in the next steps. Its results stay with New year offer.",
    );
  });
});

describe("batchLabel", () => {
  const b = (over: Partial<VoiceBatch>): VoiceBatch => ({
    id: "b", created_at: "2026-12-02T04:30:00Z", source_kind: "first", source_name: null, added_count: 1,
    counts: { interested: 0, not_interested: 0, no_answer: 0, queued: 0, dialing: 0, cancelled: 0 }, cost_inr: 0,
    ...over,
  });
  it("names each kind of list with its India-time date", () => {
    expect(batchLabel(b({ source_kind: "group", source_name: "Chennai leads" }))).toBe("2 Dec · Group · Chennai leads");
    expect(batchLabel(b({ created_at: "2026-12-04T05:00:00Z", source_kind: "csv", source_name: "chennai-dec.csv" })))
      .toBe("4 Dec · CSV · chennai-dec.csv");
    expect(batchLabel(b({ created_at: "2026-12-06T05:00:00Z", source_kind: "paste" }))).toBe("6 Dec · Pasted numbers");
    expect(batchLabel(b({ created_at: "2026-11-30T05:00:00Z" }))).toBe("30 Nov · First list");
    expect(batchLabel(b({ created_at: "2026-12-01T05:00:00Z", source_kind: "again" }))).toBe("1 Dec · Called again");
  });
  it("a late-evening UTC time is the next day in India", () => {
    expect(batchLabel(b({ created_at: "2026-12-01T20:00:00Z", source_kind: "paste" }))).toBe("2 Dec · Pasted numbers");
  });
});

describe("batchShort and batchLine", () => {
  const b = (over: Partial<VoiceBatch>): VoiceBatch => ({
    id: "b", created_at: "2026-12-04T05:00:00Z", source_kind: "first", source_name: null, added_count: 1200,
    counts: { interested: 0, not_interested: 0, no_answer: 0, queued: 0, dialing: 0, cancelled: 0 }, cost_inr: 0,
    ...over,
  });
  it("the call list's Added column", () => {
    expect(batchShort(b({ source_kind: "paste" }))).toBe("4 Dec · Pasted");
    expect(batchShort(b({ source_kind: "csv", source_name: "chennai-dec.csv" }))).toBe("4 Dec · CSV");
    expect(batchShort(b({}))).toBe("4 Dec · First list");
  });
  it("the line under the Added filter", () => {
    expect(batchLine(b({ source_kind: "csv", source_name: "chennai-dec.csv", added_count: 303 })))
      .toBe("Added on 4 Dec from chennai-dec.csv. 303 people.");
    expect(batchLine(b({ source_kind: "group", source_name: "Chennai leads", added_count: 1 })))
      .toBe("Added on 4 Dec from the group Chennai leads. 1 person.");
    expect(batchLine(b({ source_kind: "paste", added_count: 12 }))).toBe("Added on 4 Dec from pasted numbers. 12 people.");
    expect(batchLine(b({}))).toBe("Added on 4 Dec from the first list. 1,200 people.");
    expect(batchLine(b({ source_kind: "again", added_count: 610 }))).toBe("Added on 4 Dec from calling the no-answers again. 610 people.");
  });
});
