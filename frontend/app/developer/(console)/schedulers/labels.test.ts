import { describe, expect, it } from "vitest";
import { jobEvery, jobName } from "./labels";

describe("scheduler labels", () => {
  it("names a known job, and reads an unknown one from its id", () => {
    expect(jobName("token-health-check")).toBe("Meta Token Health");
    expect(jobName("silence-nudge")).toBe("Silence nudge");
  });

  it("says how often a job runs from its real schedule", () => {
    expect(jobEvery(60)).toBe("every 1 min");
    expect(jobEvery(120)).toBe("every 2 min");
    expect(jobEvery(4 * 3600)).toBe("every 4 h");
    expect(jobEvery(30)).toBe("every 30 s");
    expect(jobEvery(5400)).toBe("every 90 min");
    expect(jobEvery(null)).toBe("daily or less often");
  });
});
