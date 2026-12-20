import { describe, expect, it } from "vitest";
import type { Journey, LeadJourney } from "@/lib/journeysApi";
import {
  COMING_LATER,
  MAX_WAIT_MINUTES,
  PRESETS,
  draftFromJourney,
  draftToBody,
  firstProblem,
  newDraft,
  newStep,
  historyText,
  nextStepText,
  waitToMinutes,
  type JourneyDraft,
} from "./journeysLogic";

const varsFor = (name: string) => (name === "visit_checkin" ? ["name"] : []);

function ready(): JourneyDraft {
  return newDraft({
    name: "After the visit",
    steps: [{ ...newStep(), wait: "1", unit: "days", text: "How are you feeling?", backup: "visit_checkin" }],
  });
}

describe("waitToMinutes", () => {
  it("allows 0 and up to 400 days, whole numbers only", () => {
    expect(waitToMinutes("0", "minutes")).toBe(0);
    expect(waitToMinutes("2", "hours")).toBe(120);
    expect(waitToMinutes("400", "days")).toBe(MAX_WAIT_MINUTES);
    expect(waitToMinutes("401", "days")).toBeNull();
    expect(waitToMinutes("1.5", "days")).toBeNull();
    expect(waitToMinutes("", "days")).toBeNull();
    expect(waitToMinutes("-1", "hours")).toBeNull();
  });
});

describe("draftToBody / draftFromJourney", () => {
  it("builds what the server stores, and reads it back the same", () => {
    const d = ready();
    d.services = ["s1"];
    d.stopReply = true;
    d.steps[0].skipOn = true;
    d.steps[0].skipTemplate = "feedback_ask";
    d.steps[0].skipHours = "24";
    d.steps.push({ ...newStep(), wait: "0", unit: "minutes", kind: "template", template: "book_again", canWait: false });
    const body = draftToBody(d, varsFor);
    expect(body).toEqual({
      name: "After the visit",
      trigger: "booking_came",
      trigger_filter: { service_ids: ["s1"] },
      stop_on_reply: true,
      stop_on_booked: true,
      enabled: false,
      steps: [
        {
          delay_minutes: 1440, message_type: "text", message_content: "How are you feeling?",
          template_name: null, template_variables: null,
          fallback_template_name: "visit_checkin", fallback_template_variables: ["name"],
          can_wait: true, skip_if_sent: { template_name: "feedback_ask", hours: 24 },
        },
        {
          delay_minutes: 0, message_type: "template", message_content: null,
          template_name: "book_again", template_variables: [],
          fallback_template_name: null, fallback_template_variables: null,
          can_wait: false, skip_if_sent: null,
        },
      ],
    });
    const back = draftFromJourney({ ...body, id: "j1", version: 2 } as Journey);
    expect(draftToBody(back, varsFor)).toEqual(body);
  });

  it("all services sends an empty filter", () => {
    expect(draftToBody(ready(), varsFor).trigger_filter).toEqual({});
  });
});

describe("firstProblem", () => {
  it("passes a complete journey", () => {
    expect(firstProblem(ready())).toBeNull();
  });
  it("uses the same words as the server", () => {
    const cases: [(d: JourneyDraft) => void, string][] = [
      [(d) => (d.name = " "), "Give the journey a name of up to 80 characters"],
      [(d) => (d.name = "x".repeat(81)), "Give the journey a name of up to 80 characters"],
      [(d) => (d.steps = []), "Add at least one step"],
      [(d) => (d.steps = Array.from({ length: 6 }, () => ready().steps[0])), "A journey can have up to 5 steps"],
      [(d) => (d.steps[0].wait = "1.5"), "Step 1: each wait must be from 0 minutes to 400 days"],
      [(d) => (d.steps[0].text = " "), "Step 1 needs a message"],
      [(d) => (d.steps[0].text = "x".repeat(1001)), "Step 1: keep the message under 1000 characters"],
      [(d) => (d.steps[0].backup = ""), "Step 1: add a backup template for customers who haven't written in 24 hours"],
      [(d) => ((d.steps[0].kind = "template"), (d.steps[0].template = "")), "Step 1: pick an approved template"],
      [(d) => ((d.steps[0].skipOn = true), (d.steps[0].skipTemplate = "")), "Step 1: pick the template that makes this step skip"],
      [(d) => ((d.steps[0].skipOn = true), (d.steps[0].skipTemplate = "feedback_ask"), (d.steps[0].skipHours = "0")), "Step 1: the skip window is from 1 to 720 hours"],
    ];
    for (const [change, words] of cases) {
      const d = ready();
      change(d);
      expect(firstProblem(d)?.message).toBe(words);
    }
  });
});

describe("PRESETS", () => {
  it("has the two that work today, and each passes once templates are picked", () => {
    expect(PRESETS.map((p) => p.key)).toEqual(["next_day_checkin", "missed_you"]);
    for (const p of PRESETS) {
      const d = p.build();
      expect(firstProblem(d)).not.toBeNull(); // templates still to pick
      d.steps.forEach((s) => {
        if (s.kind === "text") s.backup = "visit_checkin";
        else s.template = "missed_you_tpl";
      });
      expect(firstProblem(d)).toBeNull();
    }
  });
  it("next-day check-in skips when the star request went in the last 24 hours", () => {
    const s = PRESETS[0].build().steps[0];
    expect([s.skipOn, s.skipTemplate, s.skipHours]).toEqual([true, "feedback_ask", "24"]);
    expect(PRESETS[0].build().trigger).toBe("booking_came");
    expect(PRESETS[1].build().trigger).toBe("booking_no_show");
  });
  it("lists the rest as coming later", () => {
    expect(COMING_LATER).toHaveLength(7);
  });
});

describe("nextStepText", () => {
  const base: LeadJourney = {
    run_id: "r1", journey_id: "j1", journey_name: "After the visit", status: "running", step: 2, steps: 3,
    next_at: "2026-12-24T04:30:00+00:00", hold_until: null, stop_words: null, finished_at: null,
  };
  it("says which step and when it goes, in IST", () => {
    expect(nextStepText(base)).toBe("Step 2 of 3 · next 24 Dec, 10:00 am");
  });
  it("says when a step is held", () => {
    expect(nextStepText({ ...base, hold_until: "2026-12-24T03:30:00+00:00" })).toBe("Step 2 of 3 · held till 24 Dec, 9:00 am");
  });
  it("says finished or stopped", () => {
    expect(nextStepText({ ...base, status: "finished", finished_at: "2026-12-02T10:00:00+00:00" })).toBe("Finished 2 Dec");
    expect(nextStepText({ ...base, status: "stopped", stop_words: "Booked again after this journey started", finished_at: "2026-12-02T10:00:00+00:00" }))
      .toBe("Stopped 2 Dec: Booked again after this journey started");
  });
});

describe("nextStepText for an older version", () => {
  it("leaves out the total when the run's step count isn't known", () => {
    expect(nextStepText({ status: "running", step: 3, steps: 0, next_at: null, hold_until: null, stop_words: null, finished_at: null }))
      .toBe("Step 3");
  });
});

describe("historyText", () => {
  it("joins the status, what went and why, skipping blanks", () => {
    expect(historyText({ step_index: 0, status: "sent_fallback", what: "visit_checkin", reason: null })).toBe("Step 1: Backup sent · visit_checkin");
    expect(historyText({ step_index: 1, status: "skipped", what: null, reason: "They already got that message recently" }))
      .toBe("Step 2: Skipped · They already got that message recently");
  });
});
