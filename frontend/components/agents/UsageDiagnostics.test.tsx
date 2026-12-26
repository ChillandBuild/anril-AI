import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { CompanionRequestLog, CompanionRequestRow } from "@/lib/api";
import { summarizeRecentRequests, UsageDiagnostics } from "./UsageDiagnostics";

const row = (change: Partial<CompanionRequestRow>): CompanionRequestRow => ({ id: 1, companion_id: "a", companion_name: "Maya", kind: "chat", external_user_id: null, status: 200, ms: 100, created_at: "", ...change });
describe("recent request diagnostics", () => {
  it("aggregates only measured stages and reported tokens, keeping coverage visible", () => {
    const rows = [row({ diagnostics: { version: 1, outcome: "done", stages_ms: { memory_retrieval: 100 }, usage: { calls: 2, calls_with_usage: 1, input_tokens: 10 } } }), row({ id: 2, status: 500, diagnostics: { version: 1, outcome: "error", stages_ms: { memory_retrieval: 300 } } }), row({ id: 3 })];
    const [group] = summarizeRecentRequests(rows);
    expect(group.errors).toBe(1);
    expect(group.measured).toBe(2);
    expect(group.stages).toEqual([{ key: "memory_retrieval", mean: 200, count: 2 }]);
    expect(group.input).toEqual({ total: 10, count: 1 });
    expect(group.output).toBeNull();
    const log: CompanionRequestLog = { requests: rows, daily: [], total: 100, errors: 1, median_ms: 100, capped: false };
    const html = renderToStaticMarkup(<UsageDiagnostics log={log} />);
    expect(html).toContain("not all requests");
    expect(html).toContain("1 of 2 model calls");
    expect(html).toContain("Not available");
  });
  it("distinguishes unavailable data from an empty sample", () => {
    expect(renderToStaticMarkup(<UsageDiagnostics log={null} />)).toContain("unavailable");
    expect(renderToStaticMarkup(<UsageDiagnostics log={{ requests: [], daily: [], total: 0, errors: 0, median_ms: null, capped: false }} />)).toContain("No recent requests");
  });
});
