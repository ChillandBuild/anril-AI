import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { FactCardField } from "@/components/agents/CharacterEditor";
import type { Companion } from "@/lib/api";

// Memory tab "Customer card" (24 Dec): off by default; chart-checked characters always have it, so locked on.
const base = {
  id: "c1", name: "Guru", industry: "general", role: "", backstory: "", speaking_style: "", sample_lines: [],
  goals: [], temperament: "", default_mood: "calm", language: "ta-en", model: "m", rules: [], knowledge_tag_id: null,
  memory_level: 2, memory_engine: "card", history_messages: 10, privacy_mode: "A", status: "draft",
} as Companion;
const html = (c: Partial<Companion>) =>
  renderToStaticMarkup(<FactCardField draft={{ ...base, ...c }} set={() => {}} errors={{}} />);

describe("FactCardField", () => {
  // Production before DRAFT_companion_fact_card.sql: rows have no fact_card key, and saving one fails. Hidden.
  it("is hidden while the database has no customer card column", () => {
    expect(html({})).toBe("");
    expect(html({ chart_guard: true })).toBe("");
  });

  it("is off and editable once the column exists", () => {
    const out = html({ fact_card: false });
    expect(out).not.toMatch(/checked/);
    expect(out).not.toMatch(/disabled/);
    expect(out).toContain("Customer card");
  });

  it("shows on when switched on", () => {
    expect(html({ fact_card: true })).toMatch(/checked/);
  });

  it("is ticked and locked for a chart-checked character", () => {
    const out = html({ chart_guard: true, fact_card: false });
    expect(out).toMatch(/checked/);
    expect(out).toMatch(/disabled/);
    expect(out).toContain("Always on for chart-checked characters.");
  });
});
