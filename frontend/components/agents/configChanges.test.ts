import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";

import type { ConfigReview } from "@/lib/configChangesApi";
import {
  UNKNOWN_SAVE_TEXT,
  createHistoryLoader,
  createReviewController,
  priceText,
  rowPrices,
  saveErrorMeaning,
  sortEntries,
  type HistoryState,
  type ReviewState,
} from "@/components/agents/configChanges";

const review = (extra: Partial<ConfigReview> = {}): ConfigReview => ({
  character: { id: "c1", name: "Meera" }, business_name: "Shop", base_version: 3, summary: "", rows: [], changed: [],
  blockers: [], can_apply: true, memory: { compatible: true, message: "" }, migration_needed: false, notes: [], ...extra,
});
const applied = { config_version: 4, changed: [], applied_at: "", already_applied: false };
const httpError = (status: number, code?: string, message = "Model is off.") =>
  Object.assign(new Error(message), { status, detail: code ? { code, message } : message });

function start(load: () => Promise<ConfigReview>, confirm: (r: ConfigReview) => Promise<typeof applied>) {
  const states: ReviewState[] = [];
  const onDone = vi.fn();
  const c = createReviewController({ load, confirm, onState: (s) => states.push(s), onDone });
  return { c, states, onDone, last: () => states[states.length - 1] };
}

describe("prices", () => {
  it("shows both, keeps 0 as a price and never invents one", () => {
    expect(priceText({ input_per_million_usd: 0.1, output_per_million_usd: 0.4 })).toBe("$0.10 in / $0.40 out per million tokens");
    expect(priceText({ input_per_million_usd: 0, output_per_million_usd: 0.075 })).toBe("$0.00 in / $0.075 out per million tokens");
    expect(priceText(null)).toBe("Price not listed");
  });
  it("only prices changed model rows", () => {
    const row = { field: "reply" as const, label: "Reply model", current: { id: "a", name: "A" }, proposed: { id: "b", name: "B" }, changed: true, current_price: null, proposed_price: null };
    expect(rowPrices(row)).toEqual({ current: "Price not listed", proposed: "Price not listed" });
    expect(rowPrices({ ...row, changed: false })).toBeNull();
    expect(rowPrices({ ...row, field: "embedding" })).toBeNull();
  });
});

describe("what a failed save means", () => {
  it("says unchanged only for a refusal", () => {
    expect(saveErrorMeaning(httpError(409, "not_applicable"))).toEqual({ kind: "refused", message: "Model is off. The live settings are unchanged." });
    expect(saveErrorMeaning(httpError(409, "config_changed")).kind).toBe("changed");
    for (const e of [new Error("Request timed out"), new Error("Server unavailable (503)"), httpError(408), new SyntaxError("bad json")]) {
      expect(saveErrorMeaning(e)).toEqual({ kind: "unknown", message: UNKNOWN_SAVE_TEXT });
    }
    expect(saveErrorMeaning(httpError(500))).toEqual({ kind: "unknown", message: `Model is off. ${UNKNOWN_SAVE_TEXT}` });
  });
});

describe("review steps", () => {
  it("opening only loads", async () => {
    const confirm = vi.fn(async () => applied);
    const t = start(async () => review(), confirm);
    await t.c.reload();
    expect(t.last().phase).toBe("ready");
    expect(confirm).not.toHaveBeenCalled();
  });

  it("sends one request for a double click, and none after success", async () => {
    const confirm = vi.fn(async () => applied);
    const t = start(async () => review(), confirm);
    await t.c.reload();
    await Promise.all([t.c.submit(), t.c.submit()]);
    await t.c.submit();
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(t.onDone).toHaveBeenCalledWith(applied);
    expect(t.c.saving()).toBe(true);
  });

  it("reloads after config_changed and waits for a new confirm", async () => {
    let version = 3;
    const confirm = vi.fn<(r: ConfigReview) => Promise<typeof applied>>().mockRejectedValueOnce(httpError(409, "config_changed")).mockResolvedValue(applied);
    const t = start(async () => review({ base_version: version++ }), confirm);
    await t.c.reload();
    await t.c.submit();
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(t.last().phase).toBe("ready");
    expect(t.last().error).toContain("Someone changed these settings");
    await t.c.submit();
    expect(confirm.mock.calls[1][0].base_version).toBe(4);
  });

  it("keeps the dialog ready after other errors", async () => {
    const t = start(async () => review(), async () => { throw new Error("Request timed out"); });
    await t.c.reload();
    await t.c.submit();
    expect(t.last()).toMatchObject({ phase: "ready", error: UNKNOWN_SAVE_TEXT });
    expect(t.onDone).not.toHaveBeenCalled();
  });

  it("never confirms when blocked, migrating or not loaded", async () => {
    for (const extra of [{ can_apply: false }, { migration_needed: true }]) {
      const confirm = vi.fn(async () => applied);
      const t = start(async () => review(extra), confirm);
      await t.c.submit();
      await t.c.reload();
      await t.c.submit();
      expect(confirm).not.toHaveBeenCalled();
    }
  });

  it("can retry a failed load", async () => {
    const load = vi.fn<() => Promise<ConfigReview>>().mockRejectedValueOnce(new Error("Nope")).mockResolvedValue(review());
    const t = start(load, async () => applied);
    await t.c.reload();
    expect(t.last()).toMatchObject({ phase: "failed", error: "Nope" });
    await t.c.reload();
    expect(t.last().phase).toBe("ready");
  });
});

describe("history", () => {
  it("is newest first", () => {
    expect(sortEntries([{ version: 1 }, { version: 3 }, { version: 2 }] as never).map((e) => e.version)).toEqual([3, 2, 1]);
  });
  it("keeps the old list when a reload fails", async () => {
    const states: HistoryState[] = [];
    const history = { character: { id: "c1", name: "M" }, can_restore: true, entries: [] };
    const load = vi.fn().mockResolvedValueOnce(history).mockRejectedValueOnce(new Error("Down"));
    const reload = createHistoryLoader(load, (s) => states.push(s));
    await reload();
    await reload();
    expect(states[states.length - 1]).toEqual({ history, loading: false, error: "Down" });
  });
});

describe("no browser storage", () => {
  it.each(["configChanges.ts", "ConfigReviewDialog.tsx", "ConfigHistory.tsx"])("%s", (file) => {
    const source = readFileSync(path.join(__dirname, file), "utf8");
    expect(source).not.toMatch(/localStorage|sessionStorage|indexedDB|document\.cookie/);
  });
});
