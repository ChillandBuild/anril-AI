import { describe, expect, it } from "vitest";
import { assignmentReasonLabel } from "./assignmentReason";

describe("assignmentReasonLabel", () => {
  it("names the person who was on leave", () => {
    expect(assignmentReasonLabel("moved_for_leave", "Ravi")).toBe("Moved: Ravi on leave");
  });
  it("still reads well when the name is missing", () => {
    expect(assignmentReasonLabel("moved_for_leave", null)).toBe("Moved: on leave");
    expect(assignmentReasonLabel("moved_for_leave", "  ")).toBe("Moved: on leave");
  });
  it("names the Leads to call list a lead was given from", () => {
    expect(assignmentReasonLabel("list_hot_chats")).toBe("Given from list: Hot chats");
    expect(assignmentReasonLabel("list_gone_quiet")).toBe("Given from list: Gone quiet");
  });
  it("keeps the old labels and shows unknown reasons as they are", () => {
    expect(assignmentReasonLabel("round_robin")).toBe("Round-robin");
    expect(assignmentReasonLabel("something_new")).toBe("something_new");
    expect(assignmentReasonLabel(null)).toBe("—");
  });
  it("labels the bulk call pressed-1 reasons", () => {
    expect(assignmentReasonLabel("bulk_call_interested")).toBe("Pressed 1 on a bulk call, given automatically");
    expect(assignmentReasonLabel("bulk_call_connect")).toBe("Pressed 1 on a bulk call, connected live");
  });
});
