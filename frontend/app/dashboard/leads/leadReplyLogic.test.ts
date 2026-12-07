import { describe, expect, it } from "vitest";
import {
  cumulativeMinutes,
  draftFromFollowUp,
  draftToBody,
  effectiveKind,
  firstProblem,
  formatSentIst,
  formatSpan,
  HISTORY_STATUS,
  leadReplyOriginFor,
  newDraft,
  segmentSummary,
  sourceSummary,
  splitMinutes,
  stopSummary,
  waitToMinutes,
} from "./leadReplyLogic";
import type { LeadReplyFollowUp } from "@/lib/api";

describe("waits", () => {
  it("turns what was typed into minutes, 1 minute to 30 days", () => {
    expect(waitToMinutes("30", "minutes")).toBe(30);
    expect(waitToMinutes("2", "hours")).toBe(120);
    expect(waitToMinutes("3", "days")).toBe(4320);
    expect(waitToMinutes("30", "days")).toBe(43200);
    expect(waitToMinutes("31", "days")).toBeNull();
    expect(waitToMinutes("0", "hours")).toBeNull();
    expect(waitToMinutes("", "hours")).toBeNull();
    expect(waitToMinutes("1.5", "hours")).toBeNull();
  });

  it("splits stored minutes into the biggest even unit", () => {
    expect(splitMinutes(30)).toEqual({ wait: "30", unit: "minutes" });
    expect(splitMinutes(120)).toEqual({ wait: "2", unit: "hours" });
    expect(splitMinutes(2880)).toEqual({ wait: "2", unit: "days" });
    expect(splitMinutes(90)).toEqual({ wait: "90", unit: "minutes" });
  });

  it("labels spans", () => {
    expect(formatSpan(30)).toBe("30 min");
    expect(formatSpan(60)).toBe("1 hour");
    expect(formatSpan(180)).toBe("3 hours");
    expect(formatSpan(1440)).toBe("1 day");
    expect(formatSpan(4320)).toBe("3 days");
    expect(formatSpan(90)).toBe("1 h 30 min");
    expect(formatSpan(1800)).toBe("1 day 6 h");
  });
});

describe("the 24-hour rule", () => {
  it("adds each wait to the ones before it", () => {
    expect(cumulativeMinutes([60, 60, null, 120])).toEqual([60, 120, 120, 240]);
  });

  it("allows only a template from 24 hours (1440 minutes) on", () => {
    expect(effectiveKind("ai", 1439)).toBe("ai");
    expect(effectiveKind("text", 1440)).toBe("template");
    expect(effectiveKind("ai", 2000)).toBe("template");
    expect(effectiveKind("template", 10)).toBe("template");
  });
});

describe("labels", () => {
  it("summarises lead types and sources", () => {
    expect(segmentSummary(["A", "B", "C", "D"])).toBe("All lead types");
    expect(segmentSummary(["C", "A"])).toBe("Hot, Cold");
    expect(segmentSummary([])).toBe("Pick at least one");
    expect(sourceSummary([])).toBe("Every source");
    expect(sourceSummary(["instant_forms", "meta_ads"])).toBe("Meta Ads, Instant forms");
    expect(stopSummary(true, true)).toBe("Booked, Lost");
    expect(stopSummary(false, false)).toBe("Nothing");
  });

  it("shows sent time in India time", () => {
    expect(formatSentIst("2026-11-30T13:10:00Z")).toMatch(/30 Nov/);
    expect(formatSentIst("2026-11-30T13:10:00Z")).toMatch(/6:40/);
  });
});

describe("saving", () => {
  const varsFor = (name: string) => (name === "plain" ? [] : ["name"]);

  it("builds the request, forcing a template after 24 hours", () => {
    const draft = newDraft({
      name: "  Meta Ads  ",
      steps: [
        { wait: "1", unit: "hours", kind: "ai", text: "", template: "", backup: "tpl_a" },
        { wait: "1", unit: "days", kind: "text", text: "hello", template: "tpl_b", backup: "tpl_a" },
      ],
    });
    const body = draftToBody(draft, varsFor);
    expect(body.name).toBe("Meta Ads");
    expect(body.steps[0]).toMatchObject({
      delay_minutes: 60,
      message_type: "ai",
      message_content: null,
      fallback_template_name: "tpl_a",
      fallback_template_variables: ["name"],
    });
    expect(body.steps[1]).toMatchObject({
      delay_minutes: 1440,
      message_type: "template",
      message_content: null,
      template_name: "tpl_b",
      template_variables: ["name"],
      fallback_template_name: null,
    });
  });

  it("keeps the text only for a text step and sends no group as null", () => {
    const body = draftToBody(
      newDraft({ steps: [{ wait: "5", unit: "minutes", kind: "text", text: "hi", template: "x", backup: "" }] }),
      varsFor,
    );
    expect(body.steps[0]).toMatchObject({ message_type: "text", message_content: "hi", template_name: null });
    expect(body.target_group_id).toBeNull();
  });

  it("flags a wait that is not a whole number in range", () => {
    const draft = newDraft({ steps: [{ wait: "1", unit: "hours", kind: "ai", text: "", template: "", backup: "" }, { wait: "x", unit: "days", kind: "ai", text: "", template: "", backup: "" }] });
    expect(firstProblem(draft)?.step).toBe(2);
    expect(firstProblem(newDraft())).toBeNull();
  });

  it("round-trips a saved follow-up into the editor", () => {
    const fu: LeadReplyFollowUp = {
      id: "1",
      name: "X",
      enabled: false,
      target_segments: ["A"],
      target_sources: ["meta_ads"],
      target_group_id: "g1",
      stop_on_booked: true,
      stop_on_lost: false,
      sent_count: 3,
      created_at: "2026-11-30T00:00:00Z",
      clock: "our_last",
      target_form_ids: ["form-1"],
      steps: [
        { delay_minutes: 120, message_type: "text", message_content: "hi", template_name: null, template_variables: null, fallback_template_name: "t", fallback_template_variables: ["name"] },
      ],
    };
    const draft = draftFromFollowUp(fu);
    expect(draft.steps[0]).toEqual({ wait: "2", unit: "hours", kind: "text", text: "hi", template: "", backup: "t" });
    expect(draft.groupId).toBe("g1");
    expect(draft.enabled).toBe(false);
    expect(draft.clock).toBe("our_last");
    expect(draft.formIds).toEqual(["form-1"]);
    const body = draftToBody(draft, varsFor);
    expect(body.clock).toBe("our_last");
    expect(body.target_form_ids).toEqual(["form-1"]);
  });

  it("defaults a new follow-up to the both clock and no forms", () => {
    const draft = newDraft();
    expect(draft.clock).toBe("both");
    expect(draft.formIds).toEqual([]);
    expect(draftToBody(draft, varsFor)).toMatchObject({ clock: "both", target_form_ids: [] });
  });
});

describe("clock words", () => {
  it("words the ladder around the clock the follow-up counts from", () => {
    expect(leadReplyOriginFor("last_reply")).toMatchObject({
      top: "Their last reply",
      after: "after their last reply",
      pillAfter: "their last message",
    });
    expect(leadReplyOriginFor("our_last")).toMatchObject({
      top: "Our last message",
      after: "after our last message",
      pillAfter: "our last message",
    });
    expect(leadReplyOriginFor("both")).toMatchObject({
      top: "Their last reply or our last message, whichever came last",
      after: "after whichever came last",
      pillAfter: "whichever came last",
      backupLabel: "Approved message if message hours push it past 24 hours",
    });
  });

  it("has Waiting and Skipped labels for history rows", () => {
    expect(HISTORY_STATUS.waiting).toEqual({ label: "Waiting", cls: "text-amber-700" });
    expect(HISTORY_STATUS.skipped).toEqual({ label: "Skipped", cls: "text-ink-muted" });
  });
});
