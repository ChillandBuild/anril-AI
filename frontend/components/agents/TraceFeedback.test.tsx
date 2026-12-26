import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { TraceFeedback } from "@/components/agents/RequestTrace";

// Production before DRAFT_companion_request_feedback.sql: feedback has nowhere to be stored, so the control is
// hidden rather than offering a Save that keeps nothing. It appears by itself once the table exists.
describe("TraceFeedback", () => {
  it("is hidden while feedback storage is pending", () => {
    expect(renderToStaticMarkup(<TraceFeedback onSave={() => {}} storagePending />)).toBe("");
  });

  it("is shown once storage exists", () => {
    const out = renderToStaticMarkup(<TraceFeedback onSave={() => {}} storagePending={false} />);
    expect(out).toContain("Feedback on this trace");
    expect(out).toContain("Save feedback");
  });
});
