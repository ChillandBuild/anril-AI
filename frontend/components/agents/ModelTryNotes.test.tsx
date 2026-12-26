import { readFileSync } from "node:fs";
import path from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { ModelTryNotes } from "@/components/agents/PlaygroundChat";

// Production with the new settings screen off (NEXT_PUBLIC_RELEASE_B_SETTINGS_UI_ENABLED unset) keeps main's
// "Use for <name>" on an old-memory character; the "Testing only" note belongs to the new settings screen.
const base = {
  trying: true, tried: "Gemini 3.5", own: "Gemini 3.1", name: "Maya", id: "c1",
  useFor: "idle" as const, useForError: "", savedModel: "",
  onAsk: () => {}, onCancel: () => {}, onSwitch: () => {},
};
const html = (p: Partial<typeof base> & { saveable: boolean }) =>
  renderToStaticMarkup(<ModelTryNotes {...base} {...p} />);

describe("ModelTryNotes", () => {
  it("offers Use for <name> when the model can be saved from here", () => {
    const out = html({ saveable: true });
    expect(out).toContain("Use for Maya");
    expect(out).toContain("Visitors still get <b>Gemini 3.1</b>");
    expect(out).not.toContain("Testing only");
  });

  it("asks to confirm before switching", () => {
    const out = html({ saveable: true, useFor: "confirm" as never });
    expect(out).toContain("Yes, switch");
    expect(out).toContain("From now on every visitor gets <b>Gemini 3.5</b> from Maya.");
  });

  it("says saved once switched", () => {
    expect(html({ saveable: true, trying: false, savedModel: "Gemini 3.5" })).toContain("Saved. Maya now answers with Gemini 3.5.");
  });

  it("is testing only with the new settings screen", () => {
    const out = html({ saveable: false });
    expect(out).toContain("Testing only. Your live agent is unchanged.");
    expect(out).not.toContain("Use for Maya");
  });

  it("shows nothing when no other model is being tried", () => {
    expect(html({ saveable: true, trying: false })).toBe("");
  });
});

// As on main: choosing another model starts over, so a half-finished "Yes, switch", an old error or an old
// "Saved." line never carries over to the newly chosen model.
describe("choosing a model in the chat", () => {
  const source = readFileSync(path.resolve(__dirname, "PlaygroundChat.tsx"), "utf8");
  it("clears the Use for step, its error and the Saved line", () => {
    const handler = source.match(/onChange=\{\(v\) => \{\s*setPick\(v === character\.model \? null : v\);([\s\S]*?)\}\}/);
    expect(handler?.[1]).toContain('setUseFor("idle")');
    expect(handler?.[1]).toContain('setUseForError("")');
    expect(handler?.[1]).toContain('setSavedModel("")');
  });
});
