import { readFileSync } from "node:fs";
import path from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/supabase/client", () => ({ createClient: () => ({ auth: {} }) }));

import { CATALOG_FIXTURE, agentPickerOptions, type CatalogPayload } from "@/lib/agentConfigApi";
import { PlaygroundModes, PlaygroundSetupsView } from "@/components/agents/PlaygroundModelTest";
import { RunDetails } from "@/components/agents/PlaygroundSetupChat";
import { PlaygroundChat } from "@/components/agents/PlaygroundChat";
import { EMPTY_DRAFT } from "@/components/agents/playgroundSetups";
import { SetupsStore, type Snapshot } from "@/components/agents/playgroundSetupsStore";

const catalog: CatalogPayload = { ...CATALOG_FIXTURE, policy_configured: true };
const lists = agentPickerOptions(catalog);
const reply = lists.replyModels[0].id;
const live = {
  engine: "mem0_oss", writer_model_id: lists.writers[0].id, reply_model_id: reply, reply_fallback_chain: [],
  embedding: catalog.embedding.model_id, config_version: 3, updated_at: null,
};

function view(change: Partial<Snapshot> = {}) {
  const store = new SetupsStore("c");
  const snap: Snapshot = { ...store.get(), status: "ready", live, catalog, lists, ...change };
  store.get = () => snap;
  return renderToStaticMarkup(<PlaygroundSetupsView store={store} snap={snap} language="en" />);
}

const testing = "Testing only. Your live agent is unchanged.";

describe("Try other models", () => {
  it("starts with nothing picked and no Testing only line", () => {
    const out = view();
    expect(out.match(/Not chosen/g)).toHaveLength(3);
    expect(out).not.toContain(testing);
    expect(out).toContain("See the cost");
    expect(out).toContain("Live agent");
  });

  it("says testing only as soon as a box differs", () => {
    const out = view({ drafts: { s: { ...EMPTY_DRAFT, reply_model_id: lists.replyModels[1].id }, a: EMPTY_DRAFT, b: EMPTY_DRAFT } });
    expect(out).toContain(testing);
    expect(out).not.toMatch(/Aira|Release B|Mem0 OSS|is live now/);
  });

  it("shows an unknown estimate as Not known, and Review is off when nothing differs", () => {
    const setup = { engine: live.engine, writer_model_id: live.writer_model_id, reply_model_id: live.reply_model_id, reply_fallback_chain: [] };
    const out = view({
      session: { id: "t", mode: "single", created_at: "", sides: [{ side: "s", setup, usable: true, reasons: [], turns: 0, messages: [] }] },
      estimate: { setups: 1, total_usd: null, sides: [], assumption: "About 500 words.", notices: [] },
    });
    expect(out).toContain("Start testing");
    expect(out).toContain("Not known");
    expect(out).not.toContain("$0");
    expect(out).not.toContain("Test message");
    expect(out).toContain("Nothing differs from your live agent.");
    expect(out).toMatch(/<button[^>]*disabled=""[^>]*>Review live changes/);
  });
});

describe("tabs", () => {
  const html = (status: Snapshot["status"]) => renderToStaticMarkup(<PlaygroundModes status={status} chat={<p>chat</p>} other={<p>other</p>} />);

  it("an old-memory character sees no second tab", () => {
    expect(html("not_applicable")).not.toContain("Try other models");
    expect(html("ready")).toContain("Try other models");
  });
});

describe("with the new settings screen on, the chat cannot change the live character", () => {
  // Production keeps that screen off (NEXT_PUBLIC_RELEASE_B_SETTINGS_UI_ENABLED unset): an old-memory character then
  // keeps main's "Use for <name>" (ModelTryNotes.test.tsx). With the screen on, the page gives the chat no save.
  const page = readFileSync(path.resolve(__dirname, "../../app/dashboard/agents/playground/page.tsx"), "utf8");

  it("has no direct save", () => {
    expect(page).toMatch(/onCharacterSaved=\{settingsScreenOn\(\) \? undefined : replace\}/);
    expect(page).toMatch(/hideModel=\{status !== "not_applicable"\}/);
  });

  it("has no model chip for a new-memory character", () => {
    const character = { id: "c", name: "Maya", model: "m", language: "en", industry: "general", history_messages: 10 };
    const chat = (hideModel: boolean) =>
      renderToStaticMarkup(
        <PlaygroundChat
          character={character as never}
          characters={[character as never]}
          onSelectCharacter={() => {}}
          hideModel={hideModel}
          sources="all"
          live={{ sources: "all" } as never}
          models={[{ id: "m", label: "Model M" }]}
          tools={[]}
          techLines={false}
        />,
      );
    expect(chat(false)).toContain('aria-label="Model"');
    expect(chat(true)).not.toContain('aria-label="Model"');
  });
});


describe("run details", () => {
  it("shows the real latest answer and marks unavailable metrics as unknown", () => {
    const store = new SetupsStore("c");
    const setup = { engine: live.engine, writer_model_id: live.writer_model_id, reply_model_id: live.reply_model_id, reply_fallback_chain: [] };
    const snap: Snapshot = { ...store.get(), session: { id: "t", mode: "single", created_at: "", sides: [{ side: "s", setup, usable: true, reasons: [], turns: 1, messages: [{ role: "assistant", text: "Actual reply", at: null }] }] } };
    const out = renderToStaticMarkup(<RunDetails snap={snap} />);
    expect(out).toContain("Actual reply");
    expect(out).toContain("Not known");
    expect(out).toContain("Retrieval");
    expect(out).toContain("Prompt handoff");
    expect(out).not.toContain("Simulated");
  });
});
