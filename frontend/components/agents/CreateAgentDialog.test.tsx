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

import { CATALOG_FIXTURE, type CatalogPayload } from "@/lib/agentConfigApi";
import { CreateAgentFields, createBlocked, type CatalogLoad } from "@/components/agents/CreateAgentDialog";
import { EMPTY_PICKS, createDraft } from "@/components/agents/createAgent";

const catalog: CatalogPayload = { ...CATALOG_FIXTURE, policy_configured: true, suggested_presets: { en: "balanced" } };
const noop = () => {};

function html(load: CatalogLoad, extra: Partial<Parameters<typeof CreateAgentFields>[0]> = {}) {
  return renderToStaticMarkup(
    <CreateAgentFields
      name="Meera" language="en" picks={EMPTY_PICKS} load={load} errors={{}}
      onName={noop} onLanguage={noop} onPick={noop} onPreset={noop} onRetry={noop} {...extra}
    />,
  );
}

describe("create form", () => {
  const ready = html({ status: "ready", catalog });

  it("starts with three empty, labelled pickers and a read-only embedding line", () => {
    for (const text of ["Choose a memory engine", "Choose a memory writer", "Choose a reply model"]) expect(ready).toContain(text);
    for (const id of ["new-memory_engine_id", "new-memory_writer_model_id", "new-reply_model_id"]) {
      expect(ready).toContain(`id="${id}-label"`);
      expect(ready).toContain(`aria-labelledby="${id}-label"`);
    }
    expect(ready).toContain("Embedding");
    expect(ready).toContain("gemini-embedding-2");
  });

  it("only suggests a preset", () => {
    expect(ready).toContain("Suggested: Balanced");
    expect(ready).toContain('type="button"');
  });

  it("says what is missing and keeps Create off", () => {
    expect(ready).toContain("Choose a memory engine, a memory writer and a reply model.");
    expect(createBlocked("Meera", EMPTY_PICKS)).toBe(true);
    const all = { memory_engine_id: "e", memory_writer_model_id: "w", reply_model_id: "r" };
    expect(createBlocked("Meera", all)).toBe(false);
    expect(createBlocked("  ", all)).toBe(true);
  });

  it("puts a server refusal next to its picker", () => {
    expect(html({ status: "ready", catalog }, { errors: { memory_writer_model_id: "Choose a memory writer." } }))
      .toContain('id="new-memory_writer_model_id-error"');
  });

  it("has loading, failed and nothing-allowed states", () => {
    expect(html({ status: "loading" })).toContain('aria-busy="true"');
    expect(html({ status: "failed" })).toContain("Try again");
    const empty = html({ status: "ready", catalog: { ...catalog, policy_configured: false } });
    expect(empty).toContain("Ask Anril");
    expect(empty).not.toContain("Choose a memory writer");
  });

  it("uses plain copy", () => {
    expect(ready).not.toMatch(/Aira|Release B|Mem0 OSS|mem0_oss|verified/i);
  });

  it("excludes writer-only models from the reply picker and reply-only models from the writer picker", () => {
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
      { status: "ready", catalog: scopedCatalog },
      { picks: EMPTY_PICKS },
    );
    const writerSection = out.slice(out.indexOf('id="new-memory_writer_model_id"'), out.indexOf('id="new-reply_model_id"'));
    const replySection = out.slice(out.indexOf('id="new-reply_model_id"'));
    expect(writerSection).toContain("Writer Only X");
    expect(writerSection).toContain("Dual Writer Z");
    expect(writerSection).not.toContain("Reply Only Y");
    expect(replySection).toContain("Reply Only Y");
    expect(replySection).not.toContain("Writer Only X");
    expect(replySection).not.toContain("Dual Writer Z");
  });

  it("greys out models with Ask Anril to turn this on when provider credentials are missing", () => {
    const withCreds: CatalogPayload = {
      ...catalog,
      provider_credentials: { google: false },
    };
    const out = html(
      { status: "ready", catalog: withCreds },
      { picks: EMPTY_PICKS },
    );
    expect(out).toContain('data-option-disabled="true">Gemini 3.8 Flash (Ask Anril to turn this on)');
    expect(out).toContain('data-option-disabled="true">Gemini 3.5 Flash Lite (Ask Anril to turn this on)');
    expect(out).not.toMatch(/API key|enter.*key|paste.*key/i);
  });
});

describe("New character", () => {
  it("creates exactly as before when the server asks for nothing", async () => {
    const create = vi.fn<(body: unknown) => Promise<{ id: string }>>().mockResolvedValue({ id: "c1" });
    await expect(createDraft(create, "New character")).resolves.toEqual({ id: "c1" });
    expect(create.mock.calls[0][0]).toEqual({ name: "New character", status: "draft" });
  });

  it("asks for picks when the server refuses for a missing one", async () => {
    const create = async () => { throw Object.assign(new Error("x"), { detail: { code: "memory_engine_required" } }); };
    await expect(createDraft(create, "New character")).resolves.toBeNull();
  });

  it("keeps any other failure an error", async () => {
    const create = async () => { throw new Error("Cannot reach server"); };
    await expect(createDraft(create, "New character")).rejects.toThrow("Cannot reach server");
  });
});
