import { describe, expect, it } from "vitest";
import { CATALOG_FIXTURE } from "@/lib/agentConfigApi";
import {
  createOnce, pickForRefusal, pickerSelectOptions, presetPicks, EMPTY_PICKS,
} from "@/components/agents/createAgent";

describe("which picker a refused create belongs to", () => {
  it.each([
    ["memory_engine_required", "memory_engine_id"],
    ["memory_writer_required", "memory_writer_model_id"],
    ["memory_writer_not_allowed", "memory_writer_model_id"],
    ["reply_model_required", "reply_model_id"],
  ])("%s", (code, field) => {
    expect(pickForRefusal({ code, message: "x" })).toBe(field);
  });

  it("is none for anything else", () => {
    expect(pickForRefusal("You already have a character with that name")).toBeNull();
    expect(pickForRefusal({ code: "other" })).toBeNull();
    expect(pickForRefusal(undefined)).toBeNull();
  });
});

describe("applying a suggested preset", () => {
  const preset = CATALOG_FIXTURE.presets.find((p) => p.id === "balanced")!;
  const open = (id: string) => ({ id, name: id, disabled: false, reason: null });
  const options = {
    engines: [open("mem0_oss")],
    writers: [open(preset.writer_model_id!)],
    replyModels: [{ ...open(preset.reply_model_id!), disabled: true, reason: "Ask Anril to turn this on" }],
  };

  it("fills the boxes that can be picked and leaves a greyed one alone", () => {
    expect(presetPicks({ ...preset, engine: "mem0_oss" }, options, EMPTY_PICKS)).toEqual({
      memory_engine_id: "mem0_oss",
      memory_writer_model_id: preset.writer_model_id,
      reply_model_id: "",
    });
  });

  it("keeps what the person already picked when the preset cannot fill it", () => {
    const kept = presetPicks(preset, options, { ...EMPTY_PICKS, reply_model_id: "mine" });
    expect(kept.reply_model_id).toBe("mine");
  });
});

describe("double-click", () => {
  it("runs the create once while the first is still going", async () => {
    const lock = { current: false };
    let calls = 0;
    let release!: () => void;
    const work = () => { calls += 1; return new Promise<void>((r) => { release = r; }); };
    const first = createOnce(lock, work);
    await createOnce(lock, work);
    release();
    await first;
    expect(calls).toBe(1);
    expect(lock.current).toBe(false);
  });
});

describe("picker options", () => {
  it("greys a model and says why in its label", () => {
    expect(pickerSelectOptions([{ id: "a", name: "Model A", disabled: true, reason: "Ask Anril to turn this on" }]))
      .toEqual([{ value: "a", label: "Model A (Ask Anril to turn this on)", disabled: true }]);
  });

  it("keeps a saved pick that is no longer listed, named and not pickable", () => {
    const out = pickerSelectOptions([], { id: "gone", name: "Old Model" });
    expect(out).toEqual([{ value: "gone", label: "Old Model (not available)", disabled: true }]);
  });
});
