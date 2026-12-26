import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/supabase/client", () => ({ createClient: () => ({ auth: {} }) }));
vi.mock("@/components/ui/Select", () => ({
  Select: ({ id, placeholder, options, "aria-labelledby": labelledBy, disabled }: {
    id?: string; placeholder?: string; options: { value: string; label: unknown; disabled?: boolean }[];
    "aria-labelledby"?: string; disabled?: boolean;
  }) => (
    <div
      id={id}
      role="combobox"
      aria-controls={id ? `${id}-list` : "select-list"}
      aria-expanded={false}
      aria-labelledby={labelledBy}
      aria-disabled={disabled || undefined}
    >
      {placeholder && <span>{placeholder}</span>}
      {options.map((o) => (
        <span key={o.value} data-option-disabled={o.disabled ? "true" : "false"}>{o.label as string}</span>
      ))}
    </div>
  ),
}));

import {
  CATALOG_FIXTURE, SAMPLE_AGENT_CONFIG_FIXTURE, SAMPLE_EFFECTIVE_CONFIG_FIXTURE,
  type AgentConfig, type CatalogPayload, type EffectiveConfig,
} from "@/lib/agentConfigApi";
import { AgentConfigPanel } from "@/components/agents/AgentConfigPanel";

const catalog: CatalogPayload = { ...CATALOG_FIXTURE, policy_configured: true, suggested_presets: { "ta-en": "companion" } };

function html(config: Partial<AgentConfig> = {}, effective: Partial<EffectiveConfig> = {}, cat: CatalogPayload = catalog) {
  return renderToStaticMarkup(
    <AgentConfigPanel
      agentId="a"
      initialConfig={{ ...SAMPLE_AGENT_CONFIG_FIXTURE, ...config }}
      initialEffective={{ ...SAMPLE_EFFECTIVE_CONFIG_FIXTURE, ...effective }}
      catalog={cat}
    />,
  );
}

describe("saved agent settings", () => {
  it("asks for a writer when none is saved and picks none", () => {
    const out = html({ writer_model_id: null }, { writer_model_id: null, unavailable_reasons: ["writer_model_not_chosen"] });
    expect(out).toContain("Choose a memory writer");
    expect(out).toContain("No memory writer chosen");
  });

  it("names a saved writer that stopped working", () => {
    const out = html({}, { unavailable_reasons: ["writer_model_retired:openai/gpt-6-luna"] });
    expect(out).toContain("GPT-6 Luna Standard can&#x27;t write memories for this agent right now. Pick another writer.");
  });

  it("says who turns a missing key on", () => {
    const out = html({}, { unavailable_reasons: ["writer:missing_credential:openrouter_standard:anril_managed"] });
    expect(out).toContain("Ask Anril to turn this on");
    expect(out).not.toContain("credential");
  });

  it("has an empty state when nothing is turned on, not a failure", () => {
    const out = html({}, {}, { ...catalog, policy_configured: false });
    expect(out).toContain("No models are turned on for your business yet");
    expect(out).not.toContain("unavailable");
  });

  it("labels every picker", () => {
    const out = html();
    for (const id of ["agent-reply-model", "agent-writer-model", "agent-memory-engine"]) {
      expect(out).toContain(`aria-labelledby="${id}-label"`);
    }
  });

  it("uses plain copy with no checked labels and no default", () => {
    expect(html()).not.toMatch(/Aira|Release B|Mem0 OSS|mem0_oss|verified|\(default\)|is the default/i);
  });

  it("keeps writer-only models out of reply picker and reply-only models out of writer picker", () => {
    const base = CATALOG_FIXTURE.models[0];
    const writerOnly = { ...base, key: "writer-only", model_id: "vendor/writer-only", display_name: "Writer Only X", can_reply: false, can_write: true };
    const replyOnly = { ...base, key: "reply-only", model_id: "vendor/reply-only", display_name: "Reply Only Y", can_reply: true, can_write: false };
    const dualWriterOnly = { ...base, key: "dual-writer", model_id: "vendor/dual-writer", display_name: "Dual Writer Z", can_reply: true, can_write: true };
    const scopedCatalog: CatalogPayload = {
      ...catalog,
      models: [writerOnly, replyOnly, dualWriterOnly],
      allowed_reply_models: [replyOnly.model_id],
      allowed_writer_models: [writerOnly.model_id, dualWriterOnly.model_id],
    };
    const out = html(
      { reply_model_id: dualWriterOnly.model_id, writer_model_id: replyOnly.model_id },
      { reply_model_id: dualWriterOnly.model_id, writer_model_id: replyOnly.model_id },
      scopedCatalog,
    );
    const replySection = out.slice(out.indexOf('id="agent-reply-model"'), out.indexOf('id="agent-memory-engine"'));
    const writerSection = out.slice(out.indexOf('id="agent-writer-model"'), out.indexOf('id="agent-embedding-fixed"'));
    expect(replySection).toContain("Reply Only Y");
    expect(replySection).not.toContain("Writer Only X");
    expect(replySection).toContain('data-option-disabled="true">Dual Writer Z (not available)');
    expect(writerSection).toContain("Writer Only X");
    expect(writerSection).toContain("Dual Writer Z");
    expect(writerSection).toContain('data-option-disabled="true">Reply Only Y (not available)');
  });

  it("greys out models with Ask Anril to turn this on when catalog credential availability is false", () => {
    const withCreds: CatalogPayload = {
      ...catalog,
      provider_credentials: { openai: false, deepseek: false },
    };
    const out = html({}, {}, withCreds);
    expect(out).toContain('data-option-disabled="true">DeepSeek V4.1 Flash 1214 (Ask Anril to turn this on)');
    expect(out).toContain('data-option-disabled="true">GPT-6 Luna Standard (Ask Anril to turn this on)');
  });
});

describe("advanced writers", () => {
  it("cannot be saved while a split writer is unpicked, and says so", async () => {
    const { specialisedWriterMissing } = await import("@/components/agents/createAgent");
    expect(specialisedWriterMissing("specialised", { semantic: "a", episodic: "", procedural: "a" })).toBe(true);
    expect(specialisedWriterMissing("specialised", { semantic: "a", episodic: "a", procedural: "a" })).toBe(false);
    expect(specialisedWriterMissing("single", null)).toBe(false);
  });
});
