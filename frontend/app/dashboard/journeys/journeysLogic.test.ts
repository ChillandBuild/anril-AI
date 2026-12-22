import { describe, expect, it } from "vitest";
import type { Journey, LeadJourney } from "@/lib/journeysApi";
import type { WaitUnit } from "../leads/leadReplyLogic";
import {
  DETAIL_FIELDS,
  MAX_WAIT_MINUTES,
  PRIORITY_OPTIONS,
  TRIGGER_LABELS,
  TRIGGER_OPTIONS,
  TRIGGER_SHORT,
  withTrigger,
  defaultFill,
  PRESETS,
  draftFromJourney,
  draftToBody,
  firstProblem,
  newDraft,
  newStep,
  historyText,
  nextStepText,
  priorityBadge,
  priorityHint,
  waitLabel,
  waitingReason,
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
      stop_on_ordered: false,
      enabled: false,
      priority: "normal",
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
  it("has the ones that work today, saved off, and each passes once templates are picked", () => {
    expect(PRESETS.map((p) => p.key)).toEqual(["next_day_checkin", "missed_you", "cart_left", "item_asked", "birthday", "reorder",
      "next_visit", "aftercare", "recall", "exchange"]);
    expect(PRESETS.every((p) => p.build().enabled === false)).toBe(true);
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
  it("each has the right start, wait and stops", () => {
    const facts = (k: string) => {
      const d = PRESETS.find((p) => p.key === k)!.build();
      return [d.trigger, `${d.steps[0].wait} ${d.steps[0].unit}`, d.steps[0].kind, d.steps.length, d.stopBooked, d.stopOrdered];
    };
    expect(facts("next_visit")).toEqual(["next_visit_due", "0 minutes", "template", 1, true, false]);
    expect(facts("recall")).toEqual(["booking_came", "180 days", "template", 1, true, false]);
    // Booking the next visit at the counter must not silently cancel these two.
    expect(facts("aftercare")).toEqual(["booking_came", "3 hours", "text", 1, false, false]);
    expect(facts("next_day_checkin")).toEqual(["booking_came", "1 days", "text", 1, false, false]);
    // Nor may a new order or booking cancel the exchange reminder.
    expect(facts("exchange")).toEqual(["order_delivered", "5 days", "template", 1, false, false]);
    expect(PRESETS.find((p) => p.key === "exchange")!.summary).toContain("7-day");
  });
  it("the new starts stop on an order where it matters, and reorder waits 30 days after delivery", () => {
    const by = (k: string) => PRESETS.find((p) => p.key === k)!.build();
    expect([by("cart_left").trigger, by("cart_left").stopOrdered]).toEqual(["cart_left", true]);
    expect([by("birthday").trigger, by("birthday").stopOrdered]).toEqual(["birthday", false]);
    const r = by("reorder");
    expect([r.trigger, r.steps[0].wait, r.steps[0].unit]).toEqual(["order_delivered", "30", "days"]);
    expect(by("cart_left").steps[0].text).toContain("{cart_link}");
  });
});

describe("starts", () => {
  it("every start has a label, a short label, a group and its details", () => {
    const keys = Object.keys(TRIGGER_LABELS);
    expect(keys).toHaveLength(13);
    expect(TRIGGER_OPTIONS.find((o) => o.value === "next_visit_due")).toEqual(
      { value: "next_visit_due", label: "Their next visit is tomorrow", group: "Bookings" });
    expect(DETAIL_FIELDS.next_visit_due).toEqual([{ key: "service", label: "Service" }, { key: "next_date", label: "Next visit date" }]);
    expect(TRIGGER_OPTIONS.map((o) => o.value).sort()).toEqual([...keys].sort());
    expect(new Set(TRIGGER_OPTIONS.map((o) => o.group))).toEqual(new Set(["Bookings", "Orders", "Shopping", "Dates", "Offers"]));
    expect(DETAIL_FIELDS.coupon_unused.map((f) => f.key)).toEqual(["code", "offer_link", "ends"]);
    expect(DETAIL_FIELDS.sale_ending_cart.map((f) => f.key)).toEqual(["item", "sale_price", "ends", "cart_link"]);
    keys.forEach((k) => expect(TRIGGER_SHORT[k as keyof typeof TRIGGER_SHORT]).toBeTruthy());
    expect(DETAIL_FIELDS.order_date_moved.map((f) => f.key)).toEqual(["order_number", "new_date"]);
    expect(DETAIL_FIELDS.birthday).toEqual([]);
  });
  it("changing the start sets its stop default and drops services outside bookings", () => {
    const d = withTrigger(newDraft({ services: ["s1"] }), "order_paid");
    expect([d.trigger, d.stopOrdered, d.services]).toEqual(["order_paid", true, []]);
    const b = withTrigger(newDraft({ services: ["s1"], stopOrdered: true }), "booking_paid");
    expect([b.stopOrdered, b.services]).toEqual([false, ["s1"]]);
    expect(withTrigger(newDraft({ services: ["s1"] }), "next_visit_due").services).toEqual(["s1"]);
  });
});

describe("offer starts", () => {
  it("an offer start saves its hours before the end, 24 by default, and stops on an order", () => {
    const d = withTrigger(ready(), "sale_ending_asked");
    expect([d.hoursBefore, d.stopOrdered]).toEqual(["24", true]);
    expect(draftToBody({ ...d, hoursBefore: "6" }, varsFor).trigger_filter).toEqual({ hours_before: 6 });
    expect(draftFromJourney({ ...(draftToBody({ ...d, hoursBefore: "6" }, varsFor) as unknown as Journey), id: "j",
      version: 1 }).hoursBefore).toBe("6");
    expect(draftToBody(withTrigger(d, "cart_left"), varsFor).trigger_filter).toEqual({});
  });
  it("refuses hours outside 1 to 168, in the server's words", () => {
    const d = withTrigger(ready(), "coupon_unused");
    expect(firstProblem({ ...d, hoursBefore: "0" })?.message).toBe("Pick 1 to 168 hours before the end");
    expect(firstProblem({ ...d, hoursBefore: "200" })?.message).toBe("Pick 1 to 168 hours before the end");
    expect(firstProblem({ ...withTrigger(ready(), "cart_left"), hoursBefore: "0" })).toBeNull();
  });
  it("refuses a step that would go out after the offer ends, in the server's words", () => {
    const d = withTrigger(ready(), "coupon_unused");
    const steps = (...w: [string, WaitUnit][]) => w.map(([wait, unit]) => ({ ...d.steps[0], wait, unit }));
    expect(firstProblem({ ...d, steps: steps(["0", "minutes"], ["23", "hours"]) })).toBeNull();
    expect(firstProblem({ ...d, steps: steps(["24", "hours"]) })).toEqual(
      { step: 1, message: "Step 1: it would go out after the offer ends (it starts 24 hours before). Shorten the waits" });
    expect(firstProblem({ ...d, steps: steps(["12", "hours"], ["12", "hours"]) })?.step).toBe(2);
  });
  it("picking an offer start makes a blank first step go out at once, and switching back undoes it", () => {
    const offer = withTrigger(newDraft(), "sale_ending_cart");
    expect(offer.steps[0]).toMatchObject({ wait: "0", unit: "minutes" });
    expect(withTrigger(offer, "cart_left").steps[0]).toEqual(newStep());
    expect(withTrigger(newDraft(), "cart_left").steps[0]).toMatchObject({ wait: "1", unit: "days" });
  });
  it("never changes a first step someone has worked on", () => {
    const chose = newDraft({ steps: [{ ...newStep(), text: "Last day of the sale!" }] });   // 1 day, on purpose
    expect(withTrigger(chose, "sale_ending_cart").steps[0]).toMatchObject({ wait: "1", unit: "days" });
    const edited = newDraft({ steps: [{ ...newStep(), wait: "3", unit: "hours" }] });
    expect(withTrigger(edited, "sale_ending_cart").steps[0]).toMatchObject({ wait: "3", unit: "hours" });
    const offerThenTyped = withTrigger(newDraft(), "coupon_unused");
    offerThenTyped.steps[0] = { ...offerThenTyped.steps[0], text: "Your code ends soon" };
    expect(withTrigger(offerThenTyped, "cart_left").steps[0]).toMatchObject({ wait: "0", unit: "minutes" });
  });
});

describe("call steps and details", () => {
  it("a call step saves its note, goes at once and needs no template", () => {
    const d = ready();
    d.steps = [{ ...newStep(), kind: "call", note: "  Ask how the fit is  " }];
    expect(firstProblem(d)).toBeNull();
    const [step] = draftToBody(d, varsFor).steps;
    expect(step).toMatchObject({ message_type: "call", note: "Ask how the fit is", can_wait: false, template_name: null,
      message_content: null, skip_if_sent: null });
    expect(draftFromJourney({ ...(draftToBody(d, varsFor) as unknown as Journey), id: "j", version: 1 }).steps[0])
      .toMatchObject({ kind: "call", note: "Ask how the fit is" });
  });
  it("refuses a call note over 200 characters, in the server's words", () => {
    const d = ready();
    d.steps = [{ ...newStep(), kind: "call", note: "x".repeat(201) }];
    expect(firstProblem(d)?.message).toBe("Step 1: keep the call note under 200 characters");
  });
  it("a template step fills each blank from the picked detail", () => {
    const d = withTrigger(ready(), "order_date_moved");
    d.steps = [{ ...newStep(), kind: "template", template: "delay_tpl", vars: ["name", "order_number", "new_date"] }];
    expect(draftToBody(d, varsFor).steps[0].template_variables).toEqual(["name", "order_number", "new_date"]);
    expect(draftToBody(d, varsFor).stop_on_ordered).toBe(false);
  });
  it("each template blank gets a real detail by default, never an empty one", () => {
    expect(defaultFill(3, DETAIL_FIELDS.order_date_moved)).toEqual(["name", "order_number", "new_date"]);
    expect(defaultFill(3, DETAIL_FIELDS.order_delivered)).toEqual(["name", "order_number", "name"]);
    expect(defaultFill(0, DETAIL_FIELDS.order_paid)).toEqual([]);
  });
  it("a new start drops picked blanks it can't fill and flags text it can't fill", () => {
    const d = withTrigger(ready(), "order_paid");
    d.steps = [
      { ...newStep(), kind: "template", template: "t", vars: ["name", "order_number"] },
      { ...newStep(), kind: "text", text: "Order {order_number} for {name}", backup: "visit_checkin" },
    ];
    const b = withTrigger(d, "birthday");
    expect(b.steps[0].vars).toEqual([]);
    expect(firstProblem(b)?.message).toBe("Step 2: {order_number} isn't a detail this start has");
    expect(firstProblem(withTrigger(b, "order_delivered"))).toBeNull();
  });
  it("services are sent only for booking starts", () => {
    const d = withTrigger(ready(), "order_paid");
    d.services = ["s1"];
    expect(draftToBody(d, varsFor).trigger_filter).toEqual({});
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

  it("says why a step waits for tomorrow without saying Waiting twice", () => {
    const reason = "Waiting for tomorrow: another journey messaged them today";
    expect(historyText({ step_index: 0, status: "waiting", what: null, reason })).toBe(`Step 1: ${reason}`);
  });
});

describe("waitingReason", () => {
  const row = { run_id: "r", what: null, reason_code: "journey_day", created_at: "2026-12-21T06:30:00Z" };
  const why = "Waiting for tomorrow: another journey messaged them today";
  const history = [{ ...row, step_index: 0, status: "sent" as const, reason: null }, { ...row, step_index: 1, status: "waiting" as const, reason: why }];
  it("is the reason of the step a running customer is held at", () => {
    expect(waitingReason({ status: "running", next_index: 1, history })).toBe(why);
    expect(waitingReason({ status: "running", next_index: 0, history })).toBeNull();
    expect(waitingReason({ status: "stopped", next_index: 1, history })).toBeNull();
  });
});

describe("priority", () => {
  it("starts at Normal, is saved, and a journey from before it had one reads as Normal", () => {
    expect(PRIORITY_OPTIONS.map((o) => o.label)).toEqual(["High", "Normal", "Low"]);
    expect(newDraft().priority).toBe("normal");
    const body = draftToBody({ ...ready(), priority: "high" }, varsFor);
    expect(body.priority).toBe("high");
    expect(draftFromJourney({ ...body, id: "j", version: 1 } as Journey).priority).toBe("high");
    expect(draftFromJourney({ ...body, priority: undefined, id: "j", version: 1 } as unknown as Journey).priority).toBe("normal");
  });
  it("shows a badge for High and Low only", () => {
    expect([priorityBadge("high"), priorityBadge("normal"), priorityBadge("low"), priorityBadge(undefined)])
      .toEqual(["High priority", null, "Low priority", null]);
  });
  it("says what it does, and that service journeys never wait", () => {
    expect(priorityHint("birthday")).toContain("one journey message a day");
    for (const t of ["order_date_moved", "booking_paid", "next_visit_due"] as const) expect(priorityHint(t)).toContain("always goes");
  });
  it("names the daily limit on a step only when the limit applies", () => {
    expect(waitLabel("booking_came")).toBe("May wait for message hours and the daily limit");
    for (const t of ["order_date_moved", "booking_paid", "next_visit_due"] as const) expect(waitLabel(t)).toBe("May wait for message hours");
  });
});
