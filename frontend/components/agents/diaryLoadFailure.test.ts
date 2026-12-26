import { describe, expect, it } from "vitest";

import { diaryLoadFailure } from "@/components/agents/PersonMemory";
import type { ApiError } from "@/lib/api";

function apiError(status: number, message: string): ApiError {
  return Object.assign(new Error(message), { status });
}

describe("diaryLoadFailure", () => {
  it("states plainly that a Release B character keeps no diary (no retry)", () => {
    const out = diaryLoadFailure(apiError(409, "The diary isn't available for this character's memory system"));
    expect(out).toEqual({ kind: "not_kept", message: "The diary isn't available for this character's memory system" });
  });

  it("treats an outage as an error the owner can retry", () => {
    expect(diaryLoadFailure(apiError(503, "")).kind).toBe("error");
    expect(diaryLoadFailure(apiError(500, "boom"))).toEqual({ kind: "error", message: "boom" });
  });
});
