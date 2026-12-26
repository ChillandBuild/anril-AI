import { readFileSync } from "node:fs";
import path from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/supabase/client", () => ({
  createClient: () => ({
    auth: { getSession: async () => ({ data: { session: { access_token: "test-token" } } }) },
  }),
}));

import {
  DEFAULT_MEMORY_EXTRACTION,
  MAX_EXTRACTION_EXAMPLES,
  MAX_EXTRACTION_RULES,
  SAMPLE_AGENT_CONFIG_FIXTURE,
  agentConfigApi,
  buildConsequentialChangeDiff,
  findExtractionValidationError,
  normalizeMemoryExtraction,
  patchFromAgentConfig,
  type AgentConfig,
  type MemoryExtractionConfig,
} from "@/lib/agentConfigApi";
import type { ConfigHistoryEntry, ConfigReview } from "@/lib/configChangesApi";
import { ConfigHistoryList } from "@/components/agents/ConfigHistory";
import { ConfigReviewBody } from "@/components/agents/ConfigReviewDialog";
import {
  ExtractionPreviewBox,
  INITIAL_EXTRACTION_PREVIEW_STATE,
  MemoryExtractionPanel,
  addExtractionExample,
  addExtractionRule,
  executeExtractionPreview,
  playgroundHrefForAgent,
  removeExtractionExample,
  removeExtractionRule,
  switchExtractionMode,
  toggleExtractionLanguage,
  updateExtractionExample,
  type ExtractionPreviewState,
} from "@/components/agents/MemoryExtractionPanel";

const BANNED_COPY = /Aira|Release B|Mem0 OSS|mem0_oss|verified|unverified|\(default\)|is the default/i;

const sampleGuidedExtraction: MemoryExtractionConfig = {
  mode: "guided",
  customer_instructions: "Remember food allergies and festival preferences.",
  assistant_instructions: "Note promised callback dates.",
  remember_rules: ["Preferred language", "Family members"],
  ignore_rules: ["One-time OTP codes"],
  languages: ["ta", "ta-en"],
  preserve_original_language: true,
  detail_level: "detailed",
  examples: [
    {
      input: "Enaku peanut allergy irukku, iniku OTP 4421.",
      remember: "Has peanut allergy.",
      ignore: "OTP 4421",
    },
  ],
  manual_instructions: "Keep manual prompt safe when toggling.",
};

describe("MemoryExtractionPanel draft helpers", () => {
  it("preserves all guided and manual draft values when switching modes", () => {
    const asManual = switchExtractionMode(sampleGuidedExtraction, "manual");
    expect(asManual.mode).toBe("manual");
    expect(asManual.customer_instructions).toBe(sampleGuidedExtraction.customer_instructions);
    expect(asManual.assistant_instructions).toBe(sampleGuidedExtraction.assistant_instructions);
    expect(asManual.remember_rules).toEqual(sampleGuidedExtraction.remember_rules);
    expect(asManual.ignore_rules).toEqual(sampleGuidedExtraction.ignore_rules);
    expect(asManual.languages).toEqual(sampleGuidedExtraction.languages);
    expect(asManual.preserve_original_language).toBe(true);
    expect(asManual.detail_level).toBe("detailed");
    expect(asManual.examples).toEqual(sampleGuidedExtraction.examples);
    expect(asManual.manual_instructions).toBe("Keep manual prompt safe when toggling.");

    const backToGuided = switchExtractionMode(asManual, "guided");
    expect(backToGuided).toEqual(sampleGuidedExtraction);
  });

  it("adds and removes remember/ignore rules bounded at 20 items", () => {
    let rules: string[] = [];
    rules = addExtractionRule(rules, "  ");
    expect(rules).toEqual([]);

    for (let i = 1; i <= MAX_EXTRACTION_RULES + 3; i += 1) {
      rules = addExtractionRule(rules, `Rule ${i}`);
    }
    expect(rules).toHaveLength(MAX_EXTRACTION_RULES);
    expect(rules[0]).toBe("Rule 1");
    expect(rules[MAX_EXTRACTION_RULES - 1]).toBe(`Rule ${MAX_EXTRACTION_RULES}`);

    // Duplicate rule is ignored cleanly
    expect(addExtractionRule(rules.slice(0, 2), "Rule 1")).toEqual(["Rule 1", "Rule 2"]);

    const afterRemove = removeExtractionRule(["Rule 1", "Rule 2", "Rule 3"], 1);
    expect(afterRemove).toEqual(["Rule 1", "Rule 3"]);
  });

  it("toggles Tamil (ta), Tanglish (ta-en), and English (en) languages cleanly", () => {
    let langs: string[] = [];
    langs = toggleExtractionLanguage(langs, "ta");
    langs = toggleExtractionLanguage(langs, "ta-en");
    langs = toggleExtractionLanguage(langs, "en");
    expect(langs).toEqual(["ta", "ta-en", "en"]);

    langs = toggleExtractionLanguage(langs, "ta-en");
    expect(langs).toEqual(["ta", "en"]);
  });

  it("adds, updates, and removes extraction examples bounded at 10 items", () => {
    let examples = addExtractionExample([]);
    expect(examples).toEqual([{ input: "", remember: "", ignore: "" }]);

    examples = updateExtractionExample(examples, 0, {
      input: "Call me after 6pm",
      remember: "Prefers calls after 6pm",
    });
    expect(examples[0]).toEqual({
      input: "Call me after 6pm",
      remember: "Prefers calls after 6pm",
      ignore: "",
    });

    for (let i = 1; i < MAX_EXTRACTION_EXAMPLES + 2; i += 1) {
      examples = addExtractionExample(examples);
    }
    expect(examples).toHaveLength(MAX_EXTRACTION_EXAMPLES);

    const trimmed = removeExtractionExample(examples, 0);
    expect(trimmed).toHaveLength(MAX_EXTRACTION_EXAMPLES - 1);
  });

  it("validates incomplete examples and computes patch/diff for weekly_tidy_enabled and memory_extraction", () => {
    expect(
      findExtractionValidationError({
        ...DEFAULT_MEMORY_EXTRACTION,
        examples: [{ input: "Hi", remember: "", ignore: "" }],
      }),
    ).toContain("remember or what to ignore");

    expect(
      findExtractionValidationError({
        ...DEFAULT_MEMORY_EXTRACTION,
        examples: [{ input: "  ", remember: "Something", ignore: "" }],
      }),
    ).toContain("needs a sample message");

    expect(findExtractionValidationError(sampleGuidedExtraction)).toBeNull();

    // Untouched older config produces empty patch
    expect(patchFromAgentConfig(SAMPLE_AGENT_CONFIG_FIXTURE, { ...SAMPLE_AGENT_CONFIG_FIXTURE })).toEqual({});

    // Toggling weekly_tidy_enabled and editing memory_extraction updates patch & diff
    const updated: AgentConfig = {
      ...SAMPLE_AGENT_CONFIG_FIXTURE,
      weekly_tidy_enabled: false,
      memory_extraction: sampleGuidedExtraction,
    };
    const patch = patchFromAgentConfig(SAMPLE_AGENT_CONFIG_FIXTURE, updated);
    expect(patch).toEqual({
      weekly_tidy_enabled: false,
      memory_extraction: sampleGuidedExtraction,
    });

    const diffs = buildConsequentialChangeDiff(SAMPLE_AGENT_CONFIG_FIXTURE, updated);
    expect(diffs.map((d) => d.field)).toEqual(["weekly_tidy_enabled", "memory_extraction"]);
    expect(diffs[0].from).toBe("On");
    expect(diffs[0].to).toBe("Off");
    expect(diffs[1].to).toBe("Guided rules");
  });

  it("normalizes missing or partial memory_extraction safely", () => {
    expect(normalizeMemoryExtraction(undefined)).toEqual(DEFAULT_MEMORY_EXTRACTION);
    expect(normalizeMemoryExtraction({ detail_level: "concise", preserve_original_language: false })).toEqual({
      ...DEFAULT_MEMORY_EXTRACTION,
      detail_level: "concise",
      preserve_original_language: false,
    });
  });
});

describe("MemoryExtractionPanel rendering & copy", () => {
  it("renders guided mode controls, multilingual toggles, examples, weekly tidy-up, and Playground link", () => {
    const html = renderToStaticMarkup(
      <MemoryExtractionPanel
        agentId="agent/with space"
        value={sampleGuidedExtraction}
        weeklyTidyEnabled
        hasUnsavedChanges
        onChange={() => {}}
        onWeeklyTidyChange={() => {}}
      />,
    );

    expect(html).toContain("Customer extraction instructions");
    expect(html).toContain("Assistant extraction instructions");
    expect(html).toContain("Remember rules");
    expect(html).toContain("Ignore rules");
    expect(html).toContain("Preferred language");
    expect(html).toContain("One-time OTP codes");
    expect(html).toContain("Tamil");
    expect(html).toContain("Tanglish");
    expect(html).toContain("English");
    expect(html).toContain("Preserve original language");
    expect(html).toContain("Memory detail level");
    expect(html).toContain("Concise");
    expect(html).toContain("Balanced");
    expect(html).toContain("Detailed");
    expect(html).toContain("Extraction examples (1/10)");
    expect(html).toContain("Has peanut allergy.");
    expect(html).toContain("Weekly memory tidy-up");
    expect(html).toContain("Once a week, Anril merges duplicate facts");
    expect(html).toContain("Settings history");
    expect(html).toContain("#settings-history");
    expect(html).toContain('href="/dashboard/agents/playground?agent=agent%2Fwith%20space"');
    expect(html).toContain("Test draft instructions in Playground");
    expect(html).toContain("Unsaved changes");
    expect(html).not.toMatch(BANNED_COPY);
  });

  it("renders manual mode textarea and weekly tidy-up off state cleanly", () => {
    const manualValue: MemoryExtractionConfig = {
      ...sampleGuidedExtraction,
      mode: "manual",
    };
    const html = renderToStaticMarkup(
      <MemoryExtractionPanel
        agentId="meera-1"
        value={manualValue}
        weeklyTidyEnabled={false}
        onChange={() => {}}
        onWeeklyTidyChange={() => {}}
      />,
    );

    expect(html).toContain('id="extraction-manual-instructions"');
    expect(html).toContain("Keep manual prompt safe when toggling.");
    expect(html).not.toContain('id="extraction-customer-instructions"');
    expect(html).toContain("Weekly tidy-up is paused");
    expect(html).not.toContain("Unsaved changes");
    expect(html).not.toMatch(BANNED_COPY);
  });

  it("encodes agentId in Playground URL helper", () => {
    expect(playgroundHrefForAgent("agent 123/abc")).toBe(
      "/dashboard/agents/playground?agent=agent%20123%2Fabc",
    );
  });

  it("contains zero banned copy in source file", () => {
    const source = readFileSync(path.resolve(__dirname, "MemoryExtractionPanel.tsx"), "utf8");
    expect(source).not.toMatch(BANNED_COPY);
  });
});

describe("Effective instruction preview", () => {
  it("runs previewExtraction endpoint with expected payload and updates preview state", async () => {
    const states: ExtractionPreviewState[] = [];
    const fetcher = vi.fn(async () => ({
      effective_instructions: "Detail level (detailed): ...",
      char_count: 28,
      warnings: ["Long-term memory is currently disabled for this character."],
    }));

    await executeExtractionPreview({
      agentId: "agent-1",
      value: sampleGuidedExtraction,
      currentResult: null,
      fetcher,
      onState: (s) => states.push(s),
    });

    expect(fetcher).toHaveBeenCalledWith("agent-1", sampleGuidedExtraction);
    expect(states[0]).toEqual({ loading: true, result: null, error: null, stale: false });
    expect(states[1]).toEqual({
      loading: false,
      result: {
        effective_instructions: "Detail level (detailed): ...",
        char_count: 28,
        warnings: ["Long-term memory is currently disabled for this character."],
      },
      error: null,
      stale: false,
    });
  });

  it("handles preview API errors and validation errors cleanly", async () => {
    const states: ExtractionPreviewState[] = [];
    const failingFetcher = vi.fn(async () => {
      throw new Error("Preview unavailable right now.");
    });

    await executeExtractionPreview({
      agentId: "agent-1",
      value: sampleGuidedExtraction,
      currentResult: null,
      fetcher: failingFetcher,
      onState: (s) => states.push(s),
    });

    expect(states[states.length - 1]).toEqual({
      loading: false,
      result: null,
      error: "Preview unavailable right now.",
      stale: false,
    });

    const invalidStates: ExtractionPreviewState[] = [];
    const neverCalled = vi.fn();
    await executeExtractionPreview({
      agentId: "agent-1",
      value: { ...DEFAULT_MEMORY_EXTRACTION, examples: [{ input: "", remember: "Fact", ignore: "" }] },
      currentResult: null,
      fetcher: neverCalled,
      onState: (s) => invalidStates.push(s),
    });
    expect(neverCalled).not.toHaveBeenCalled();
    expect(invalidStates[0].error).toContain("needs a sample message");
  });

  it("calls POST /api/v1/companions/:id/config/extraction-preview via agentConfigApi.previewExtraction", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({ effective_instructions: "Compiled", char_count: 8, warnings: [] }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    const originalFetch = globalThis.fetch;
    globalThis.fetch = fetchMock as unknown as typeof fetch;
    try {
      const res = await agentConfigApi.previewExtraction("agent/1", sampleGuidedExtraction);
      expect(res).toEqual({ effective_instructions: "Compiled", char_count: 8, warnings: [] });
      const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
      expect(url).toContain("/api/v1/companions/agent%2F1/config/extraction-preview");
      expect(init.method).toBe("POST");
      expect(JSON.parse(String(init.body))).toEqual({ memory_extraction: sampleGuidedExtraction });
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("renders preview instructions, char count, warnings, stale indicator, and error states", () => {
    const successHtml = renderToStaticMarkup(
      <ExtractionPreviewBox
        state={{
          loading: false,
          result: {
            effective_instructions: "Always remember:\n- Preferred language",
            char_count: 37,
            warnings: ["Guided instructions are ignored while manual mode is active."],
          },
          error: null,
          stale: true,
        }}
        onPreview={() => {}}
      />,
    );
    expect(successHtml).toContain("Always remember:");
    expect(successHtml).toContain("Preferred language");
    expect(successHtml).toContain("37 characters");
    expect(successHtml).toContain("Guided instructions are ignored while manual mode is active.");
    expect(successHtml).toContain("Draft changed");
    expect(successHtml).not.toMatch(BANNED_COPY);

    const errorHtml = renderToStaticMarkup(
      <ExtractionPreviewBox
        state={{ ...INITIAL_EXTRACTION_PREVIEW_STATE, error: "Could not load preview." }}
        onPreview={() => {}}
      />,
    );
    expect(errorHtml).toContain("Could not load preview.");
    expect(errorHtml).toContain('role="alert"');
  });
});

describe("ConfigHistory & ConfigReviewDialog compatibility with new fields", () => {
  it("renders weekly_tidy and memory_extraction history and review rows without breaking", () => {
    const entry: ConfigHistoryEntry = {
      id: "e3",
      version: 3,
      at: "2026-12-25T10:00:00Z",
      by: { id: "u1", name: "Asha" },
      origin: "Character settings",
      changed: [
        { field: "weekly_tidy", label: "Weekly tidy-up", from: "Enabled", to: "Disabled" },
        {
          field: "memory_extraction",
          label: "Memory extraction",
          from: "Default (balanced)",
          to: "Guided (concise): Remember food allergies only.",
        },
      ],
      config: {
        engine: { id: "mem0_oss", name: "Mem0 Native" },
        writer: { id: "openai/gpt-6-luna", name: "GPT-6 Luna Standard" },
        reply: { id: "deepseek/deepseek-v4.1-flash-1214", name: "DeepSeek V4.1 Flash 1214" },
        fallback: [],
      },
      is_current: true,
      restorable: false,
      not_restorable_reason: "This is the version in use now.",
    };
    const historyHtml = renderToStaticMarkup(
      <ConfigHistoryList
        state={{
          history: { character: { id: "c1", name: "Meera" }, can_restore: true, entries: [entry] },
          loading: false,
          error: "",
        }}
        notice=""
        onRetry={() => {}}
        onRestore={() => {}}
      />,
    );
    expect(historyHtml).toContain("Weekly tidy-up");
    expect(historyHtml).toContain("Enabled → Disabled");
    expect(historyHtml).toContain("Memory extraction");

    const review: ConfigReview = {
      character: { id: "c1", name: "Meera" },
      business_name: "Lotus Clinic",
      base_version: 2,
      summary: "",
      rows: [
        {
          field: "weekly_tidy",
          label: "Weekly tidy-up",
          current: { id: "enabled", name: "Enabled" },
          proposed: { id: "disabled", name: "Disabled" },
          changed: true,
          current_price: null,
          proposed_price: null,
        },
        {
          field: "memory_extraction",
          label: "Memory extraction",
          current: { id: "default", name: "Default (balanced)" },
          proposed: { id: "manual", name: "Manual: Only save confirmed travel dates." },
          changed: true,
          current_price: null,
          proposed_price: null,
        },
      ],
      changed: ["weekly_tidy", "memory_extraction"],
      blockers: [],
      can_apply: true,
      memory: { compatible: true, message: "Saved customer memories stay as they are." },
      migration_needed: false,
      notes: [],
    };
    const reviewHtml = renderToStaticMarkup(
      <ConfigReviewBody state={{ phase: "ready", review, error: "" }} onRetry={() => {}} />,
    );
    expect(reviewHtml).toContain("Weekly tidy-up");
    expect(reviewHtml).toContain("Memory extraction");
    expect(reviewHtml).toContain("Manual: Only save confirmed travel dates.");
  });
});
