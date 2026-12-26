import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/supabase/client", () => ({ createClient: () => ({ auth: {} }) }));

import { configChangesApi, type ConfigHistoryEntry } from "@/lib/configChangesApi";
import { ConfigHistory, ConfigHistoryList, restoreActions } from "@/components/agents/ConfigHistory";
import { restoredText, type HistoryState } from "@/components/agents/configChanges";

const named = (name: string) => ({ id: name, name });
const entry = (version: number, extra: Partial<ConfigHistoryEntry> = {}): ConfigHistoryEntry => ({
  id: `e${version}`, version, at: "2026-12-20T10:30:00Z", by: { id: "u", name: "Asha" }, origin: "Playground",
  changed: [{ field: "reply", label: "Reply model", from: "Old", to: "New" }],
  config: { engine: named("Engine A"), writer: named("Writer A"), reply: named("Reply A"), fallback: [] },
  is_current: false, restorable: true, not_restorable_reason: null, ...extra,
});
const state = (entries: ConfigHistoryEntry[], can_restore = true): HistoryState => ({
  history: { character: { id: "c1", name: "Meera" }, can_restore, entries }, loading: false, error: "",
});
const html = (s: HistoryState, notice = "") =>
  renderToStaticMarkup(<ConfigHistoryList state={s} notice={notice} onRetry={() => {}} onRestore={() => {}} />);

describe("settings history", () => {
  it("lists newest first with who, where, change, models and Live now", () => {
    const out = html(state([entry(1), entry(2, { is_current: true })]));
    expect(out.indexOf("Version 2")).toBeLessThan(out.indexOf("Version 1"));
    for (const text of ["Asha", "Playground", "20 Dec 2026", "Old → New", "Engine A", "Writer A", "Reply A", "Restore this configuration"]) {
      expect(out).toContain(text);
    }
    expect(out.match(/Live now/g)).toHaveLength(1);
  });

  it("hides the button without the right, and explains a version that cannot come back", () => {
    expect(html(state([entry(1)], false))).not.toContain("Restore this configuration");
    const out = html(state([entry(1, { restorable: false, not_restorable_reason: "That model was removed." })]));
    expect(out).toMatch(/<button[^>]*disabled=""/);
    expect(out).toContain("That model was removed.");
  });

  it("has loading, empty, error and restored states", () => {
    expect(renderToStaticMarkup(<ConfigHistory characterId="c1" />)).toContain('aria-busy="true"');
    expect(html(state([]))).toContain("No settings changes yet.");
    const failed = html({ history: null, loading: false, error: "Down" });
    expect(failed).toContain("Try again");
    expect(failed).not.toContain("No settings changes yet.");
    expect(html(state([entry(1)]), restoredText(5))).toContain("Restored. Version 5 is live now.");
  });

  it("reviews without saving, then restores with the reviewed version", async () => {
    const reviewRestore = vi.spyOn(configChangesApi, "reviewRestore").mockResolvedValue({ base_version: 7 } as never);
    const restore = vi.spyOn(configChangesApi, "restore").mockResolvedValue({ config_version: 8 } as never);
    const actions = restoreActions("c1", "e1");
    const review = await actions.load();
    expect(reviewRestore).toHaveBeenCalledWith("c1", "e1");
    expect(restore).not.toHaveBeenCalled();
    await actions.confirm(review);
    expect(restore).toHaveBeenCalledWith("c1", "e1", 7);
  });
});
