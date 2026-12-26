import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/supabase/client", () => ({ createClient: () => ({ auth: {} }) }));
vi.mock("@/lib/playgroundSetupsApi", () => ({
  playgroundSetupsApi: {
    state: vi.fn(), create: vi.fn(), erase: vi.fn(), reset: vi.fn(), change: vi.fn(),
    newChat: vi.fn(), estimate: vi.fn(), chat: vi.fn(), activity: vi.fn(),
  },
}));
vi.mock("@/lib/configChangesApi", () => ({ configChangesApi: { review: vi.fn(), apply: vi.fn() } }));
vi.mock("@/lib/agentConfigApi", async (original) => {
  const real = await original<typeof import("@/lib/agentConfigApi")>();
  return { ...real, agentConfigApi: { getCatalog: vi.fn(), getConfig: vi.fn() } };
});

import { CATALOG_FIXTURE, agentConfigApi } from "@/lib/agentConfigApi";
import { configChangesApi, type ConfigReview } from "@/lib/configChangesApi";
import { playgroundSetupsApi, type SetupEstimate, type SetupReply, type SetupSession, type SetupSide, type SetupsState } from "@/lib/playgroundSetupsApi";
import { POLL_EVERY_MS, POLL_FOR_MS, SetupsStore } from "@/components/agents/playgroundSetupsStore";

const api = vi.mocked(playgroundSetupsApi);
const catalog = { ...CATALOG_FIXTURE, policy_configured: true };
const setup = { engine: "mem0_oss", writer_model_id: "w1", reply_model_id: "r1", reply_fallback_chain: [] as string[] };
const live = { ...setup, embedding: "e", config_version: 3, updated_at: null };

const session = (mode: "single" | "compare", turns = 0): SetupSession => ({
  id: "t1", mode, created_at: "2026-01-01",
  sides: (mode === "single" ? (["s"] as SetupSide[]) : (["a", "b"] as SetupSide[])).map((side) => ({
    side, setup: side === "b" ? { ...setup, reply_model_id: "r2" } : setup, usable: true, reasons: [], turns,
    messages: turns ? [{ role: "user" as const, text: "old", at: null }, { role: "assistant" as const, text: "ok", at: null }] : [],
  })),
});
const state = (s: SetupSession | null): SetupsState => ({ character: { id: "c", name: "Maya" }, live, sessions: s ? [s] : [] });
const reply = (text: string): SetupReply => ({
  reply: { text } as SetupReply["reply"], problem: null, turn: 1, models_used: [], latency_ms: 900, supplied_memories: [],
});
const activity = (pending = 0) => ({
  side: "s" as const, memories: [], saves: { pending, failed: 0, completed: 0 }, spend: [],
  total_cost_usd: null, total_cost_state: "unknown" as const, totals: { playground_usd: null, live_usd: null },
});
const estimate = (total: number): SetupEstimate => ({ setups: 1, total_usd: total, sides: [], assumption: "", notices: [] });
const refusal = (status: number, code: string) => Object.assign(new Error(code), { status, detail: { code, message: code } });

async function opened(s: SetupSession | null) {
  api.state.mockResolvedValue(state(s));
  const store = new SetupsStore("c");
  await store.load();
  if (s && s.sides.some((side) => side.turns > 0)) store.start();
  return store;
}

beforeEach(() => {
  vi.useRealTimers();
  try { sessionStorage.clear(); } catch { /* unavailable */ }
  vi.resetAllMocks();
  vi.mocked(agentConfigApi.getCatalog).mockResolvedValue(catalog);
  vi.mocked(agentConfigApi.getConfig).mockRejectedValue(new Error("none"));
  api.activity.mockResolvedValue(activity());
  api.estimate.mockResolvedValue(estimate(0.01));
});

describe("opening", () => {
  it("pre-picks nothing", async () => {
    const store = await opened(null);
    for (const d of Object.values(store.get().drafts)) expect(d).toEqual({ engine: "", writer_model_id: "", reply_model_id: "", fallback: null });
    expect(api.create).not.toHaveBeenCalled();
  });

  it("is not offered for an old-memory character", async () => {
    api.state.mockRejectedValue(refusal(409, "not_applicable"));
    const store = new SetupsStore("c");
    await store.load();
    expect(store.get().status).toBe("not_applicable");
  });

  it("is not offered where this feature is switched off, so the old Playground stays as it was", async () => {
    api.state.mockRejectedValue(Object.assign(new Error("Not Found"), { status: 404, detail: "Not Found" }));
    const store = new SetupsStore("c");
    await store.load();
    expect(store.get().status).toBe("not_applicable");
  });

  it("sends nothing until Start testing", async () => {
    const store = await opened(null);
    api.create.mockResolvedValue({ session: session("single"), estimate: { setups: 1, total_usd: null, sides: [], assumption: "", notices: [] } });
    const { engines, writers, replyModels } = store.get().lists;
    store.setDraft("s", { engine: engines[0].id, writer_model_id: writers[0].id, reply_model_id: replyModels[0].id, fallback: [] });
    await store.prepare();
    expect(api.create).toHaveBeenCalledTimes(1);
    expect(await store.send("hi")).toBe(false);
    expect(api.chat).not.toHaveBeenCalled();
  });
});

describe("copy live settings", () => {
  it("leaves a model that cannot be tested unpicked", async () => {
    const store = await opened(null);
    store.copyLive("s");
    expect(store.get().drafts.s.reply_model_id).toBe("");
    expect(store.get().note).toContain("not available for testing");
  });

  it("preserves an available live backup model without a warning note", async () => {
    const reply = CATALOG_FIXTURE.models.find((m) => m.can_reply)!;
    const backup = CATALOG_FIXTURE.models.find((m) => m.can_reply && m.model_id !== reply.model_id)!;
    const writer = CATALOG_FIXTURE.models.find((m) => m.can_write)!;
    const liveWithBackup = {
      engine: "mem0_oss",
      writer_model_id: writer.model_id,
      reply_model_id: reply.model_id,
      reply_fallback_chain: [backup.model_id],
      embedding: "e",
      config_version: 3,
      updated_at: null,
    };
    api.state.mockResolvedValue({ character: { id: "c", name: "Maya" }, live: liveWithBackup, sessions: [] });
    const store = new SetupsStore("c");
    await store.load();
    store.copyLive("s");
    expect(store.get().drafts.s.fallback).toEqual([backup.model_id]);
    expect(store.get().note).toBeNull();
  });

  it("preserves the live backup model when copying live settings, even if not available for testing", async () => {
    const reply = CATALOG_FIXTURE.models.find((m) => m.can_reply)!.model_id;
    const writer = CATALOG_FIXTURE.models.find((m) => m.can_write)!.model_id;
    const liveWithBackup = {
      engine: "mem0_oss",
      writer_model_id: writer,
      reply_model_id: reply,
      reply_fallback_chain: ["vendor/missing-backup"],
      embedding: "e",
      config_version: 3,
      updated_at: null,
    };
    api.state.mockResolvedValue({ character: { id: "c", name: "Maya" }, live: liveWithBackup, sessions: [] });
    const store = new SetupsStore("c");
    await store.load();
    store.copyLive("s");
    expect(store.get().drafts.s.fallback).toEqual(["vendor/missing-backup"]);
    expect(store.get().note).toContain("not available for testing");
  });
});

describe("compare chat", () => {
  it("sends one typed message to both sides with each side's turn", async () => {
    const store = await opened(session("compare", 1));
    api.chat.mockResolvedValue(reply("yes"));
    await store.send("hello");
    expect(api.chat.mock.calls.map((c) => [c[2], c[3].message, c[3].turn])).toEqual([["a", "hello", 1], ["b", "hello", 1]]);
  });

  it("keeps A when B fails, and Try again calls only B", async () => {
    const store = await opened(session("compare"));
    store.start();
    api.chat.mockImplementation(async (_c, _s, side) => {
      if (side === "b") throw refusal(500, "boom");
      return reply("from A");
    });
    await store.send("hello", "ta");
    const [a] = store.get().session!.sides;
    expect(a.messages.at(-1)?.text).toBe("from A");
    expect(store.get().sides.b?.problem).toBe("boom");
    expect(store.canSend()).toBe(false);

    api.chat.mockReset();
    api.chat.mockResolvedValue(reply("from B"));
    await store.retry("b");
    expect(api.chat.mock.calls.at(-1)?.[3].reply_language).toBe("ta");
    expect(api.chat.mock.calls.map((c) => [c[2], c[3].turn])).toEqual([["b", 0]]);
    expect(store.canSend()).toBe(true);
    expect(store.get().session!.sides[0].messages.at(-1)?.text).toBe("from A");
  });

  it("says Still answering when the server is busy", async () => {
    const store = await opened(session("compare", 1));
    api.chat.mockRejectedValue(refusal(409, "busy"));
    await store.send("hello");
    expect(store.get().sides.a?.problem).toBe("Still answering");
  });

  it("shows the saved answer on already_answered instead of asking again", async () => {
    const store = await opened(session("single", 1));
    api.chat.mockRejectedValue(refusal(409, "already_answered"));
    api.state.mockResolvedValue(state(session("single", 2)));
    await store.send("hello");
    expect(store.get().sides.s?.problem).toBeNull();
    expect(store.get().session!.sides[0].turns).toBe(2);
    expect(api.chat).toHaveBeenCalledTimes(1);
  });

  it("counts a side's saved answer once when the other side's failure reads it first", async () => {
    const store = await opened(session("compare"));
    store.start();
    let answerB: (r: SetupReply) => void = () => {};
    api.chat.mockImplementation((_c, _s, side) =>
      side === "a" ? Promise.reject(refusal(500, "boom")) : new Promise<SetupReply>((r) => (answerB = r)));
    // B's answer is already saved on the server when A's failure makes the screen read the test again.
    const [a, b] = session("compare", 1).sides;
    api.state.mockResolvedValue(state({ ...session("compare"), sides: [{ ...a, turns: 0, messages: [] }, b] }));
    const sent = store.send("hello");
    await vi.waitFor(() => expect(store.get().sides.a?.problem).toBe("boom"));
    answerB(reply("ok"));
    await sent;
    const saved = store.get().session!.sides[1];
    expect([saved.turns, saved.messages.length]).toEqual([1, 2]);
    expect(store.get().sides.b?.pending).toBeNull();
    expect(store.get().sides.b?.meta[1]?.latency_ms).toBe(900);
  });
});

describe("late answers", () => {
  async function inFlight() {
    const store = await opened(session("single", 1));
    let answer: (r: SetupReply) => void = () => {};
    api.chat.mockReturnValue(new Promise<SetupReply>((r) => (answer = r)));
    const sent = store.send("hello");
    return { store, finish: async () => { answer(reply("late")); await sent; } };
  }

  it("are dropped after Start over", async () => {
    const { store, finish } = await inFlight();
    api.reset.mockResolvedValue({ session: session("single") });
    await store.startOver();
    await finish();
    expect(store.get().session!.sides[0].messages).toEqual([]);
  });

  it("are dropped after leaving", async () => {
    const { store, finish } = await inFlight();
    store.dispose();
    await finish();
    expect(store.get().session!.sides[0].messages).toHaveLength(2);
  });
});

describe("changing the setup", () => {
  it.each([["kept", "Test memories kept. Earlier test chats are not read again."], ["fresh", "Started fresh with no test memories."]] as const)(
    "says memories were %s",
    async (memories, note) => {
      const store = await opened(session("single", 1));
      store.setDraft("s", { ...store.get().drafts.s, reply_model_id: "r2" });
      api.change.mockResolvedValue({ session: session("single", 1), memories, estimate: estimate(0.01) });
      await store.change();
      expect(store.get().note).toBe(note);
    },
  );
});

describe("changing the setup before Start testing", () => {
  it("shows the new setup's cost instead of waiting for one that never comes", async () => {
    const store = await opened(session("single"));
    store.setDraft("s", { ...store.get().drafts.s, reply_model_id: "r2" });
    api.change.mockResolvedValue({ session: session("single"), memories: "kept", estimate: estimate(0.02) });
    await store.change();
    expect(store.get().estimate?.total_usd).toBe(0.02);
  });
});

describe("activity polling", () => {
  it("polls while saves wait and stops after two minutes", async () => {
    vi.useFakeTimers();
    api.activity.mockResolvedValue(activity(1));
    const store = await opened(session("single", 1));
    await vi.advanceTimersByTimeAsync(POLL_FOR_MS + POLL_EVERY_MS);
    const calls = api.activity.mock.calls.length;
    expect(calls).toBeGreaterThan(20);
    expect(store.get().pollStopped).toBe(true);
    await vi.advanceTimersByTimeAsync(POLL_EVERY_MS * 5);
    expect(api.activity.mock.calls.length).toBe(calls);
  });

  it("stops when nothing waits, and on leaving", async () => {
    vi.useFakeTimers();
    const store = await opened(session("single", 1));
    await vi.advanceTimersByTimeAsync(POLL_EVERY_MS * 3);
    expect(api.activity).toHaveBeenCalledTimes(1);
    api.activity.mockResolvedValue(activity(1));
    store.refreshActivity();
    await vi.advanceTimersByTimeAsync(1);
    store.dispose();
    await vi.advanceTimersByTimeAsync(POLL_EVERY_MS * 3);
    expect(api.activity).toHaveBeenCalledTimes(2);
  });
});

describe("going live", () => {
  const review = { base_version: 3 } as ConfigReview;

  it("reviews only the changed fields and applies only on confirm", async () => {
    const store = await opened(session("compare", 1));
    expect(store.proposal("a")).toEqual({});
    expect(store.proposal("b")).toEqual({ reply_model_id: "r2" });
    await store.review(store.proposal("b"));
    expect(configChangesApi.review).toHaveBeenCalledWith("c", { reply_model_id: "r2" });
    expect(configChangesApi.apply).not.toHaveBeenCalled();
    await store.apply(store.proposal("b"), review);
    expect(configChangesApi.apply).toHaveBeenCalledWith("c", { proposed: { reply_model_id: "r2" }, base_version: 3, origin: "playground" });
    await store.applied({ config_version: 4, changed: ["reply"], applied_at: "", already_applied: false });
    expect(store.get().note).toBe("Version 4 is live now.");
  });
});


it("requires cost acknowledgement on a resumed session without proof", async () => {
  api.state.mockResolvedValue(state(session("single", 1)));
  const store = new SetupsStore("c");
  await store.load();
  expect(store.get().started).toBe(false);
  expect(await store.send("hello")).toBe(false);
  store.start();
  expect(store.get().started).toBe(true);
});


it("blocks a retry when the original language is unavailable", async () => {
  const s = session("compare", 1);
  s.sides[1].turns = 0;
  s.sides[1].messages = [];
  const store = await opened(s);
  await store.retry("b");
  expect(api.chat).not.toHaveBeenCalled();
  expect(store.get().sides.b?.problem).toContain("original reply language");
});
