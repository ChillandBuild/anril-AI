import { afterEach, describe, expect, it, vi } from "vitest";
import { leaveWithGuard, setLeaveGuard } from "./leave-guard";

afterEach(() => setLeaveGuard(null));

describe("leaving a page with unsaved text", () => {
  it("goes at once when nothing is unsaved", () => {
    const go = vi.fn();
    leaveWithGuard(go);
    expect(go).toHaveBeenCalledOnce();
  });

  it("hands the move to the page that has unsaved text, until the guard is removed", () => {
    const go = vi.fn();
    const ask = vi.fn();
    setLeaveGuard(ask);
    leaveWithGuard(go);
    expect(go).not.toHaveBeenCalled();
    expect(ask).toHaveBeenCalledWith(go);
    setLeaveGuard(null);
    leaveWithGuard(go);
    expect(go).toHaveBeenCalledOnce();
  });
});
