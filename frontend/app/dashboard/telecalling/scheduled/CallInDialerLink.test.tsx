import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { CallInDialerLink, dialerHref } from "./CallInDialerLink";

// Regression (2026-12-03): Call on Scheduled calls used to place the call right there, on a page
// with no wrap-up form. A Not-picked call then never got an outcome, so its call-back stayed
// pending with no retry. Call must open the Dialer instead, with the lead and the call-back pinned,
// so the Dialer's own wrap-up closes or reschedules it.
describe("Call on Scheduled calls", () => {
  const callback = { id: "job-7", lead_id: "lead-42" };

  it("points at the Dialer with the lead and the call-back", () => {
    expect(dialerHref(callback)).toBe("/dashboard/telecalling?lead_id=lead-42&callback_job_id=job-7");
  });

  it("is a link to the Dialer, not a button that dials from this page", () => {
    const html = renderToStaticMarkup(<CallInDialerLink callback={callback} />);
    expect(html).toContain('href="/dashboard/telecalling?lead_id=lead-42&amp;callback_job_id=job-7"');
    expect(html).not.toContain("<button");
    expect(html).toContain("Call");
  });
});
