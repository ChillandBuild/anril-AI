import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/supabase/client", () => ({ createClient: () => ({ auth: {} }) }));

import type { LiveSetup, SetupSideState } from "@/lib/playgroundSetupsApi";
import {
  EMPTY_DRAFT,
  behindSide,
  costText,
  differsFromLive,
  draftFrom,
  isComplete,
  numText,
  owedMessage,
  presetDraft,
  proposalFor,
  usdText,
} from "@/components/agents/playgroundSetups";

const live: LiveSetup = {
  engine: "mem0_oss", writer_model_id: "w1", reply_model_id: "r1", reply_fallback_chain: ["f1"],
  embedding: "e", config_version: 3, updated_at: null,
};

const side = (s: "a" | "b", turns: number, asked: string[] = []): SetupSideState => ({
  side: s, setup: live, usable: true, reasons: [], turns,
  messages: asked.flatMap((text) => [{ role: "user" as const, text, at: null }, { role: "assistant" as const, text: "ok", at: null }]),
});

describe("what differs from live", () => {
  it("an empty box is not a difference, any filled one that differs is", () => {
    expect(differsFromLive(EMPTY_DRAFT, live, true)).toBe(false);
    expect(differsFromLive(draftFrom(live), live, true)).toBe(false);
    expect(differsFromLive({ ...EMPTY_DRAFT, reply_model_id: "r2" }, live, true)).toBe(true);
    expect(differsFromLive({ ...draftFrom(live), fallback: [] }, live, true)).toBe(true);
    expect(differsFromLive({ ...draftFrom(live), fallback: [] }, live, false)).toBe(false);
  });

  it("proposes only the changed fields", () => {
    expect(proposalFor(live, live, true)).toEqual({});
    expect(proposalFor({ ...live, reply_model_id: "r2" }, live, true)).toEqual({ reply_model_id: "r2" });
    expect(proposalFor({ ...live, reply_fallback_chain: [] }, live, true)).toEqual({ reply_fallback_chain: [] });
    expect(proposalFor({ ...live, reply_fallback_chain: [] }, live, false)).toEqual({});
  });

  it("needs every box, and a fallback answer only when the client may use one", () => {
    const d = { engine: "mem0_oss", writer_model_id: "w", reply_model_id: "r", fallback: null };
    expect(isComplete(d, false)).toBe(true);
    expect(isComplete(d, true)).toBe(false);
    expect(isComplete({ ...d, fallback: [] }, true)).toBe(true);
  });

  it("a preset never fills a greyed model", () => {
    const lists = {
      engines: [{ id: "mem0_oss", name: "Mem0", disabled: false, reason: null }],
      writers: [{ id: "w", name: "W", disabled: true, reason: "Not available" }],
      replyModels: [{ id: "r", name: "R", disabled: false, reason: null }],
    };
    const preset = { id: "companion", label: "C", version: "1", engine: "mem0_oss", writer_model_id: "w", reply_model_id: "r" } as const;
    expect(presetDraft({ ...preset }, lists, EMPTY_DRAFT)).toEqual({ ...EMPTY_DRAFT, engine: "mem0_oss", reply_model_id: "r" });
  });
});

describe("unknown amounts", () => {
  it("says Not known, never $0", () => {
    expect(usdText(null)).toBe("Not known");
    expect(numText(null)).toBe("Not known");
    expect(costText(null, "final")).toBe("Not known");
    expect(costText(0.5, "unknown")).toBe("Not known");
    expect(costText(null, "pending")).toBe("Not final yet");
    expect(costText(0.5, "pending")).toBe("$0.50 (Not final yet)");
    expect(usdText(0.000123)).toBe("$0.000123");
  });
});

describe("turns", () => {
  it("finds the side behind and the message it owes", () => {
    const sides = [side("a", 1, ["hi"]), side("b", 0)];
    expect(behindSide(sides)).toBe("b");
    expect(owedMessage(sides, "b")).toBe("hi");
    expect(owedMessage(sides, "a")).toBeNull();
    expect(behindSide([side("a", 1), side("b", 1)])).toBeNull();
  });
});
