import {
  agentConfigApi,
  agentPickerOptions,
  deriveCustomerAllowedPolicy,
  type CatalogPayload,
  type EffectiveConfig,
} from "@/lib/agentConfigApi";
import { configChangesApi, type ConfigApplied, type ConfigProposal, type ConfigReview } from "@/lib/configChangesApi";
import {
  playgroundSetupsApi,
  type LiveSetup,
  type SetupEstimate,
  type SetupMode,
  type SetupReply,
  type SetupSession,
  type SetupSide,
  type SetupsState,
  type SideActivity,
} from "@/lib/playgroundSetupsApi";
import {
  EMPTY_DRAFT,
  behindSide,
  choiceOf,
  draftFrom,
  errorCode,
  errorText,
  isComplete,
  owedMessage,
  proposalFor,
  sameChoice,
  type Draft,
  type Lists,
} from "@/components/agents/playgroundSetups";

export const POLL_EVERY_MS = 4000;
export const POLL_FOR_MS = 120_000;

/** What an answer came with. Kept for this screen only; a reload shows the saved text. */
export interface AnswerMeta {
  models_used: SetupReply["models_used"];
  latency_ms: number;
  memories: SetupReply["supplied_memories"];
}

export interface SideView {
  /** The message now waiting for its answer. */
  pending: string | null;
  problem: string | null;
  /** By position in the side's messages. */
  meta: Record<number, AnswerMeta>;
  activity: SideActivity | null;
  activityError: string | null;
}

export const EMPTY_SIDE: SideView = { pending: null, problem: null, meta: {}, activity: null, activityError: null };

export interface Snapshot {
  status: "loading" | "ready" | "not_applicable" | "error";
  loadError: string | null;
  characterName: string;
  live: LiveSetup | null;
  catalog: CatalogPayload | null;
  lists: Lists;
  allowFallbacks: boolean;
  mode: SetupMode;
  drafts: Record<SetupSide, Draft>;
  session: SetupSession | null;
  estimate: SetupEstimate | null;
  /** false = the estimate is showing and nothing has been sent. */
  started: boolean;
  sides: Partial<Record<SetupSide, SideView>>;
  busy: string | null;
  error: string | null;
  note: string | null;
  pollStopped: boolean;
}

const NO_LISTS: Lists = { engines: [], writers: [], replyModels: [] };

const INITIAL: Snapshot = {
  status: "loading",
  loadError: null,
  characterName: "",
  live: null,
  catalog: null,
  lists: NO_LISTS,
  allowFallbacks: false,
  mode: "single",
  drafts: { s: EMPTY_DRAFT, a: EMPTY_DRAFT, b: EMPTY_DRAFT },
  session: null,
  estimate: null,
  started: false,
  sides: {},
  busy: null,
  error: null,
  note: null,
  pollStopped: false,
};

export const sidesOf = (mode: SetupMode): SetupSide[] => (mode === "single" ? ["s"] : ["a", "b"]);

/**
 * Everything "Try other models" does for one character. One store per character: `dispose` on leaving,
 * and every answer that arrives for an old screen (`epoch`) is dropped.
 */
export class SetupsStore {
  private snap: Snapshot = INITIAL;
  private listeners = new Set<() => void>();
  private epoch = 0;
  private alive = true;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private pollSince: number | null = null;

  private metadata = new Map<string, string>();
  constructor(readonly characterId: string) {}
  private key(session: SetupSession, kind: string) { return `pg:${this.characterId}:${session.id}:${kind}`; }
  private read(key: string): string | null {
    if (this.metadata.has(key)) return this.metadata.get(key)!;
    try { return sessionStorage.getItem(key); } catch { return null; }
  }
  private write(key: string, value: string) {
    this.metadata.set(key, value);
    try { sessionStorage.setItem(key, value); } catch { /* In-memory protection remains active. */ }
  }
  private configKey(session: SetupSession) { return this.key(session, `ack:${JSON.stringify(session.sides.map((s) => [s.side, s.setup]))}`); }
  private languageKey(session: SetupSession, side: SetupSide, turn: number) { return this.key(session, `language:${side}:${turn}`); }

  subscribe = (fn: () => void) => {
    this.listeners.add(fn);
    return () => {
      this.listeners.delete(fn);
    };
  };

  get = () => this.snap;

  private set(change: Partial<Snapshot>) {
    if (!this.alive) return;
    this.snap = { ...this.snap, ...change };
    this.listeners.forEach((fn) => fn());
  }

  private side(side: SetupSide): SideView {
    return this.snap.sides[side] ?? EMPTY_SIDE;
  }

  private setSide(side: SetupSide, change: Partial<SideView>) {
    this.set({ sides: { ...this.snap.sides, [side]: { ...this.side(side), ...change } } });
  }

  private current(epoch: number) {
    return this.alive && epoch === this.epoch;
  }

  /** Forgets everything in flight. */
  private turnOver() {
    this.epoch += 1;
    this.stopPolling();
    this.pollSince = null;
    this.failed = {};
  }

  open = () => {
    this.alive = true;
    void this.load();
  };

  dispose = () => {
    this.turnOver();
    this.alive = false;
  };

  load = async () => {
    this.turnOver();
    const epoch = this.epoch;
    this.set({ ...INITIAL });
    try {
      const state = await playgroundSetupsApi.state(this.characterId);
      if (!this.current(epoch)) return;
      const [catalog, config] = await Promise.all([
        agentConfigApi.getCatalog(),
        agentConfigApi.getConfig(this.characterId).catch(() => null),
      ]);
      if (!this.current(epoch)) return;
      const effective: EffectiveConfig | null = config?.effective ?? null;
      const allowed = deriveCustomerAllowedPolicy(catalog, effective);
      this.set({
        status: "ready",
        catalog,
        lists: agentPickerOptions(catalog, { allowed, effective }),
        allowFallbacks: allowed.allow_fallbacks,
      });
      await this.adopt(state, epoch);
    } catch (err) {
      if (!this.current(epoch)) return;
      const e = err as { status?: number };
      // 404: this feature is switched off on the server (as in production today), so keep the old Playground.
      if (e.status === 404 || (e.status === 409 && errorCode(err) === "not_applicable")) this.set({ status: "not_applicable" });
      else this.set({ status: "error", loadError: errorText(err, "Could not load the test setups.") });
    }
  };

  /** Shows the newest session the server has. */
  private async adopt(state: SetupsState, epoch: number) {
    const session = [...state.sessions].sort((a, b) => b.created_at.localeCompare(a.created_at))[0] ?? null;
    this.set({ characterName: state.character.name, live: state.live });
    if (!session) return;
    const drafts = { ...this.snap.drafts };
    session.sides.forEach((s) => (drafts[s.side] = draftFrom(s.setup)));
    const started = this.read(this.key(session, "change-pending")) !== "yes" && this.read(this.configKey(session)) === "yes";
    this.set({ session, mode: session.mode, drafts, started });
    if (session.sides.some((s) => s.turns > 0 || s.messages.length > 0)) this.refreshActivity();
    if (!started) await this.loadEstimate(session.id, epoch);
  }

  private async loadEstimate(sessionId: string, epoch: number) {
    try {
      const estimate = await playgroundSetupsApi.estimate(this.characterId, sessionId);
      if (this.current(epoch)) this.set({ estimate });
    } catch (err) {
      if (this.current(epoch)) this.set({ error: errorText(err, "Could not work out the cost.") });
    }
  }

  retryEstimate = () => {
    const { session } = this.snap;
    if (!session) return;
    this.set({ error: null });
    void this.loadEstimate(session.id, this.epoch);
  };

  /** Re-reads live settings and this session, keeping what each answer came with. */
  reload = async (): Promise<boolean> => {
    const epoch = this.epoch;
    try {
      const state = await playgroundSetupsApi.state(this.characterId);
      if (!this.current(epoch)) return false;
      const id = this.snap.session?.id;
      let session = state.sessions.find((s) => s.id === id) ?? null;
      // A slower read must not undo an answer that has arrived since: turns only ever go up here.
      const local = this.snap.session;
      if (session && local) {
        session = {
          ...session,
          sides: session.sides.map((s) => {
            const mine = local.sides.find((x) => x.side === s.side);
            return mine && mine.turns > s.turns ? mine : s;
          }),
        };
      }
      this.set({ live: state.live, characterName: state.character.name, ...(id ? { session } : {}) });
      return true;
    } catch {
      return false;
    }
  };

  // -- picking ---------------------------------------------------------------

  setMode = (mode: SetupMode) => {
    if (!this.snap.session) this.set({ mode, error: null });
  };

  setDraft = (side: SetupSide, draft: Draft) => this.set({ drafts: { ...this.snap.drafts, [side]: draft }, note: null });

  /** A live model that is greyed or not offered for testing is left unpicked; backup models are preserved. */
  copyLive = (side: SetupSide) => {
    const { live, lists } = this.snap;
    if (!live) return;
    const open = (id: string, options: Lists["engines"]) => (options.some((o) => o.id === id && !o.disabled) ? id : "");
    const fallback = [...(live.reply_fallback_chain ?? [])];
    const unavailableFallback = fallback.some((id) => !open(id, lists.replyModels));
    const draft = {
      engine: open(live.engine, lists.engines),
      writer_model_id: open(live.writer_model_id, lists.writers),
      reply_model_id: open(live.reply_model_id, lists.replyModels),
      fallback,
    };
    this.setDraft(side, draft);
    if (!draft.engine || !draft.writer_model_id || !draft.reply_model_id) {
      this.set({ note: "Some live models are not available for testing, so those boxes are empty." });
    } else if (unavailableFallback) {
      this.set({ note: "Your live backup model is not available for testing." });
    }
  };

  clear = (side: SetupSide) => this.setDraft(side, EMPTY_DRAFT);

  copyAtoB = () => this.setDraft("b", { ...this.snap.drafts.a });

  private ready(): boolean {
    return sidesOf(this.snap.mode).every((s) => isComplete(this.snap.drafts[s], this.snap.allowFallbacks));
  }

  private setups() {
    const { mode, drafts, allowFallbacks } = this.snap;
    return Object.fromEntries(sidesOf(mode).map((s) => [s, choiceOf(drafts[s], allowFallbacks)]));
  }

  /** One server action at a time; a double click never runs it twice. */
  private async act(name: string, work: (epoch: number) => Promise<void>) {
    if (this.snap.busy) return;
    this.set({ busy: name, error: null, note: null });
    try {
      await work(this.epoch);
    } catch (err) {
      this.set({ error: errorText(err) });
    } finally {
      this.set({ busy: null });
    }
  }

  /** Makes the session and gets its cost. No AI call is made. */
  prepare = () =>
    this.act("prepare", async (epoch) => {
      if (!this.ready() || this.snap.session) return;
      const made = await playgroundSetupsApi.create(this.characterId, { mode: this.snap.mode, setups: this.setups() });
      if (!this.current(epoch)) return;
      this.set({ session: made.session, estimate: made.estimate, started: false, sides: {} });
    });

  start = () => {
    if (this.snap.session && this.snap.estimate) { this.write(this.configKey(this.snap.session), "yes"); this.write(this.key(this.snap.session, "change-pending"), "no"); this.set({ started: true }); }
  };

  private fresh(session: SetupSession | null, extra: Partial<Snapshot> = {}) {
    this.turnOver();
    this.set({ session, sides: {}, pollStopped: false, ...extra });
  }

  endTest = () =>
    this.act("end", async () => {
      const { session } = this.snap;
      if (!session) return;
      await playgroundSetupsApi.erase(this.characterId, session.id);
      this.fresh(null, { estimate: null, started: false });
    });

  startOver = () =>
    this.act("reset", async () => {
      const { session } = this.snap;
      if (!session) return;
      const r = await playgroundSetupsApi.reset(this.characterId, session.id);
      this.fresh(r.session);
      this.refreshActivity();
    });

  newChat = () =>
    this.act("newchat", async () => {
      const { session } = this.snap;
      if (!session) return;
      const r = await playgroundSetupsApi.newChat(this.characterId, session.id);
      this.fresh(r.session);
      this.refreshActivity();
    });

  /** Single mode: the running test takes the boxes' setup. */
  change = () =>
    this.act("change", async () => {
      const { session, mode, drafts, allowFallbacks } = this.snap;
      if (!session || mode !== "single" || !this.ready()) return;
      this.write(this.key(session, "change-pending"), "yes");
      this.set({ started: false, estimate: null });
      const r = await playgroundSetupsApi.change(this.characterId, session.id, choiceOf(drafts.s, allowFallbacks));
      this.fresh(r.session, {
        estimate: r.estimate,
        started: false,
        note: r.memories === "kept" ? "Test memories kept. Earlier test chats are not read again." : "Started fresh with no test memories.",
      });
      this.refreshActivity();
    });

  /** Compare: a new setup means erasing this test and making another; its cost shows before anything is sent. */
  restartCompare = () =>
    this.act("restart", async () => {
      const { session, mode } = this.snap;
      if (!session || mode !== "compare" || !this.ready()) return;
      const setups = this.setups();
      await playgroundSetupsApi.erase(this.characterId, session.id);
      this.fresh(null, { estimate: null, started: false });
      const epoch = this.epoch;
      const made = await playgroundSetupsApi.create(this.characterId, { mode, setups });
      if (this.current(epoch)) this.set({ session: made.session, estimate: made.estimate });
    });

  changed(side: SetupSide): boolean {
    const { session, drafts, allowFallbacks } = this.snap;
    const saved = session?.sides.find((s) => s.side === side)?.setup;
    if (!saved || !isComplete(drafts[side], allowFallbacks)) return false;
    const next = choiceOf(drafts[side], allowFallbacks);
    return !sameChoice(next, allowFallbacks ? saved : { ...saved, reply_fallback_chain: [] });
  }

  // -- chat ------------------------------------------------------------------

  canSend(): boolean {
    const { session, started, busy, sides } = this.snap;
    if (!session || !started || busy) return false;
    if (session.sides.some((s) => !s.usable || sides[s.side]?.pending != null)) return false;
    // With one setup a new message simply gives up on the failed one. Compare must stay level.
    if (session.mode === "single") return true;
    return behindSide(session.sides) === null && session.sides.every((s) => !sides[s.side]?.problem);
  }

  send = async (text: string, replyLanguage?: string) => {
    const message = text.trim();
    const { session } = this.snap;
    if (!message || !session || !this.canSend()) return false;
    this.set({ note: null, error: null });
    session.sides.forEach((s) => this.write(this.languageKey(session, s.side, s.turns), JSON.stringify(replyLanguage ?? "")));
    await Promise.all(session.sides.map((s) => this.ask(s.side, message, replyLanguage)));
    return true;
  };

  /** "Try again" for one side only. Reads the server first: a lost answer may already be saved. */
  retry = async (side: SetupSide) => {
    const before = this.snap.session;
    if (!before || this.side(side).pending !== null) return;
    const mine = before.sides.find((s) => s.side === side);
    const message = this.owed(side);
    if (!mine || !message) return;
    const savedLanguage = this.read(this.languageKey(before, side, mine.turns));
    if (savedLanguage === null) { this.setSide(side, { problem: "The original reply language is unavailable. Start over to continue safely." }); return; }
    let replyLanguage: string;
    try { const parsed: unknown = JSON.parse(savedLanguage); if (typeof parsed !== "string") throw new Error(); replyLanguage = parsed; }
    catch { this.setSide(side, { problem: "The original reply language is unavailable. Start over to continue safely." }); return; }
    const epoch = this.epoch;
    this.setSide(side, { pending: message, problem: null });
    await this.reload();
    if (!this.current(epoch)) return;
    const now = this.snap.session?.sides.find((s) => s.side === side);
    if (now && now.turns > mine.turns) {
      delete this.failed[side];
      this.setSide(side, { pending: null });
      this.refreshActivity();
      return;
    }
    await this.ask(side, message, replyLanguage);
  };

  /** The message this side still has to answer, if any. */
  owed(side: SetupSide): string | null {
    const { session } = this.snap;
    if (!session) return null;
    return this.failed[side] ?? owedMessage(session.sides, side);
  }

  /** Messages that got no answer, so they can be sent again even when no other side has them. */
  private failed: Partial<Record<SetupSide, string>> = {};

  private async ask(side: SetupSide, message: string, replyLanguage?: string) {
    const epoch = this.epoch;
    const session = this.snap.session;
    const mine = session?.sides.find((s) => s.side === side);
    if (!session || !mine) return;
    const turn = mine.turns;
    delete this.failed[side];
    this.setSide(side, { pending: message, problem: null });
    const fail = (problem: string) => {
      this.failed[side] = message;
      this.setSide(side, { pending: null, problem });
    };
    try {
      const r = await playgroundSetupsApi.chat(this.characterId, session.id, side, {
        message,
        turn,
        ...(replyLanguage ? { reply_language: replyLanguage } : {}),
      });
      if (!this.current(epoch)) return;
      if (!r.reply) fail(r.problem ?? "This model did not answer.");
      else this.answered(side, message, r, turn);
    } catch (err) {
      if (!this.current(epoch)) return;
      const code = errorCode(err);
      await this.reload();   // the answer may have been saved even though it never arrived
      if (!this.current(epoch)) return;
      const now = this.snap.session?.sides.find((s) => s.side === side);
      if (now && now.turns > turn) this.setSide(side, { pending: null, problem: null });
      else fail(code === "busy" ? "Still answering" : errorText(err, "No answer arrived."));
    }
    this.refreshActivity();
  }

  private answered(side: SetupSide, message: string, r: SetupReply, turn: number) {
    const session = this.snap.session;
    if (!session) return;
    let at = 0;
    const sides = session.sides.map((s) => {
      if (s.side !== side) return s;
      // The other side's failure re-reads the test, so this answer may already be here.
      if (s.turns > turn) {
        at = s.messages.length - 1;
        return s;
      }
      at = s.messages.length + 1;
      return {
        ...s,
        turns: s.turns + 1,
        messages: [
          ...s.messages,
          { role: "user" as const, text: message, at: null },
          { role: "assistant" as const, text: r.reply?.text ?? "", at: null },
        ],
      };
    });
    const meta = { models_used: r.models_used, latency_ms: r.latency_ms, memories: r.supplied_memories };
    this.set({ session: { ...session, sides } });
    this.setSide(side, { pending: null, problem: null, meta: { ...this.side(side).meta, [at]: meta } });
  }

  // -- activity --------------------------------------------------------------

  private stopPolling() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }

  /** Reads each side's activity, then again every 4 s while saves wait, for up to 2 minutes. */
  refreshActivity = () => {
    this.stopPolling();
    this.pollSince = Date.now();
    this.set({ pollStopped: false });
    void this.readActivity();
  };

  private async readActivity() {
    const epoch = this.epoch;
    const session = this.snap.session;
    if (!session) return;
    await Promise.all(
      session.sides.map(async ({ side }) => {
        try {
          const activity = await playgroundSetupsApi.activity(this.characterId, session.id, side);
          if (this.current(epoch)) this.setSide(side, { activity, activityError: null });
        } catch (err) {
          if (this.current(epoch)) this.setSide(side, { activityError: errorText(err, "Could not load the activity.") });
        }
      }),
    );
    if (!this.current(epoch)) return;
    const waiting = session.sides.some((s) => (this.side(s.side).activity?.saves.pending ?? 0) > 0);
    if (!waiting) return;
    if (Date.now() - (this.pollSince ?? 0) >= POLL_FOR_MS) {
      this.set({ pollStopped: true });
      return;
    }
    this.stopPolling();
    this.timer = setTimeout(() => void this.readActivity(), POLL_EVERY_MS);
  }

  // -- going live ------------------------------------------------------------

  /** Only what differs from live, for this side of the running test. */
  proposal(side: SetupSide): ConfigProposal {
    const { session, live, allowFallbacks } = this.snap;
    const setup = session?.sides.find((s) => s.side === side)?.setup;
    return setup && live ? proposalFor(setup, live, allowFallbacks) : {};
  }

  review = (proposed: ConfigProposal): Promise<ConfigReview> => configChangesApi.review(this.characterId, proposed);

  apply = (proposed: ConfigProposal, review: ConfigReview): Promise<ConfigApplied> =>
    configChangesApi.apply(this.characterId, { proposed, base_version: review.base_version, origin: "playground" });

  applied = async (result: ConfigApplied) => {
    await this.reload();
    this.set({ note: `Version ${result.config_version} is live now.` });
  };
}
