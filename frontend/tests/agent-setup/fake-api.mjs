// Stand-in for the Anril API: loopback only, made-up data, state in memory. Never talks to anything else.
import http from "node:http";
import {
  CATALOG, PRICES, EMBED, EMBED_PRICE, LUNA, FLASH, CHAR_NEW, CHAR_OLD, companion, liveConfig, effectiveOf, startHistory, nameOf,
} from "./fake-data.mjs";

const PORT = Number(process.env.FAKE_API_PORT || 8766);
let S;

function reset() {
  S = {
    flags: {}, log: [], seq: 0,
    characters: [companion(CHAR_NEW, "Meera"), companion(CHAR_OLD, "Ravi")],
    live: { [CHAR_NEW]: liveConfig(CHAR_NEW), [CHAR_OLD]: liveConfig(CHAR_OLD) },
    history: { [CHAR_NEW]: startHistory(), [CHAR_OLD]: [] },
    sessions: { [CHAR_NEW]: [] },
  };
}
reset();

const legacy = (id) => id === CHAR_OLD;
const nextId = (p) => `${p}-${++S.seq}`;
const fail = (status, code, message, extra) => ({ status, body: { detail: { code, message, ...extra } } });
const ok = (body) => ({ status: 200, body });
const take = (flag) => {
  const v = S.flags[flag];
  delete S.flags[flag];
  return v;
};
const choiceOfLive = (c) => ({
  engine: c.engine, writer_model_id: c.writer_model_id, reply_model_id: c.reply_model_id, fallback: [...c.reply_fallback_chain],
});

/** One saved change: bumps the version and adds a history entry, as the real server does. */
function commit(id, patch, origin, by = "Priya Raman") {
  const c = S.live[id];
  const before = choiceOfLive(c);
  Object.assign(c, patch);
  c.config_version += 1;
  const after = choiceOfLive(c);
  const labels = { writer_model_id: ["writer", "Memory writer"], reply_model_id: ["reply", "Reply model"] };
  const changed = Object.entries(labels)
    .filter(([k]) => before[k] !== after[k])
    .map(([k, [field, label]]) => ({ field, label, from: nameOf(before[k]), to: nameOf(after[k]) }));
  S.history[id].forEach((h) => {
    if (h.why === "This is the live version.") Object.assign(h, { restorable: true, why: null });
  });
  S.history[id].push({
    id: nextId("h"), version: c.config_version, at: new Date().toISOString(), origin, by,
    config: { engine: after.engine, writer: after.writer_model_id, reply: after.reply_model_id, fallback: after.fallback },
    changed, restorable: false, why: "This is the live version.",
  });
}

const named = (id) => ({ id, name: nameOf(id) });
const historyBody = (id) => ({
  character: { id, name: S.characters.find((c) => c.id === id)?.name ?? "" },
  can_restore: true,
  entries: S.history[id].map((h) => ({
    id: h.id, version: h.version, at: h.at, by: { id: null, name: h.by }, origin: h.origin, changed: h.changed,
    config: { engine: named(h.config.engine), writer: named(h.config.writer), reply: named(h.config.reply), fallback: h.config.fallback.map(named) },
    is_current: h.version === S.live[id].config_version, restorable: h.restorable, not_restorable_reason: h.why,
  })),
});

function review(id, proposed) {
  const c = S.live[id];
  const want = {
    engine: proposed.engine ?? c.engine,
    writer: proposed.writer_model_id ?? c.writer_model_id,
    reply: proposed.reply_model_id ?? c.reply_model_id,
    embedding: EMBED,
    fallback: (proposed.reply_fallback_chain ?? c.reply_fallback_chain).join("|"),
  };
  const have = { engine: c.engine, writer: c.writer_model_id, reply: c.reply_model_id, embedding: EMBED, fallback: c.reply_fallback_chain.join("|") };
  const label = { engine: "Memory engine", writer: "Memory writer", reply: "Reply model", embedding: "Embedding (fixed)", fallback: "Fallback" };
  const show = (f, v) => (f === "fallback" ? { id: null, name: v ? v.split("|").map(nameOf).join(", ") : "None" } : f === "embedding" ? { id: v, name: "Gemini Embedding 2" } : named(v));
  const price = (f, v) => (f === "writer" || f === "reply" ? PRICES[v] ?? null : null);
  const rows = Object.keys(label).map((f) => ({
    field: f, label: label[f], current: show(f, have[f]), proposed: f === "embedding" ? { id: EMBED, name: "Unchanged" } : show(f, want[f]), changed: have[f] !== want[f],
    current_price: price(f, have[f]), proposed_price: price(f, want[f]),
  }));
  const changed = rows.filter((r) => r.changed).map((r) => r.field);
  return {
    character: { id, name: S.characters.find((x) => x.id === id).name }, business_name: "Sunrise Tutors",
    base_version: c.config_version,
    summary: "These changes will affect new conversations in your connected applications. Existing customer memories will be preserved.",
    rows, changed, blockers: [], can_apply: changed.length > 0, memory: { compatible: true, message: "Saved customer memories stay as they are and work with this change." }, migration_needed: false,
    notes: changed.includes("writer") ? ["Memory saves already waiting may be written by the new memory writer."] : [],
  };
}

/** Applies a reviewed change, unless the flags say someone else got there first. */
function apply(id, proposed, base, origin) {
  if (take("configChangedOnce")) commit(id, { writer_model_id: "google/gemini-3.5-flash-lite" }, "Character settings", "Arun Kumar");
  if (base !== S.live[id].config_version) return fail(409, "config_changed", "These settings were changed by someone else.");
  const changed = review(id, proposed).changed;
  const patch = {};
  for (const k of ["engine", "writer_model_id", "reply_model_id", "reply_fallback_chain"]) if (proposed[k] !== undefined) patch[k] = proposed[k];
  commit(id, patch, origin);
  if (take("loseApply")) return { drop: true };   // saved, but the answer never reaches the browser
  return ok({ config_version: S.live[id].config_version, changed, applied_at: new Date().toISOString(), already_applied: false });
}

const restoreProposal = (h) => ({
  engine: h.config.engine, writer_model_id: h.config.writer, reply_model_id: h.config.reply, reply_fallback_chain: h.config.fallback,
});

// ---- playground test setups (kept apart from the live setup) -----------------

const newSide = (side, setup) => ({ side, setup, usable: true, reasons: [], turns: 0, messages: [], memories: [], waits: 0, saved: 0, held: false, spend: false });
const publicSession = (s) => ({
  id: s.id, mode: s.mode, created_at: s.created_at,
  sides: s.sides.map(({ side, setup, usable, reasons, turns, messages }) => ({ side, setup, usable, reasons, turns, messages })),
});

// ASSUMPTION and notices word for word from backend/app/companion/playground_setups.py.
const ASSUMPTION = "A rough figure for one short message, not a bill: the character's instructions plus about " +
  "6,000 characters of chat and memories, the longest reply allowed, one memory save and one memory search. " +
  "Real messages can cost less or more.";
const NOTICE_WRITER = "The memory writer changed. This test keeps the test memories it already has; earlier messages are not read again.";
const NOTICE_FRESH = "This test starts with no memories. Nothing is copied from real customers.";
const NOTICE_HELD = "If a provider gives no final cost for a test call, this business's AI calls can pause until Anril settles it.";

function estimate(s) {
  const sides = s.sides.map(({ side, setup }) => {
    const roles = ["reply", "writer", "embedding"].map((role) => {
      const model = role === "reply" ? setup.reply_model_id : role === "writer" ? setup.writer_model_id : EMBED;
      const price = role === "embedding" ? { input_per_million_usd: EMBED_PRICE, output_per_million_usd: null } : PRICES[model] ?? null;
      const out = role === "embedding" ? 0 : 1024;
      return {
        role, model,
        input_per_million_usd: price?.input_per_million_usd ?? null,
        output_per_million_usd: price?.output_per_million_usd ?? null,
        estimated_usd: price ? Number(((price.input_per_million_usd * 6500 + (price.output_per_million_usd ?? 0) * out) / 1e6).toFixed(6)) : null,
      };
    });
    const unknown = roles.some((r) => r.estimated_usd === null);
    return { side, roles, total_usd: unknown ? null : roles.reduce((a, r) => a + r.estimated_usd, 0) };
  });
  const unknown = sides.some((x) => x.total_usd === null);
  const fresh = !s.writerChanged && s.sides.every((x) => x.turns === 0);
  const notices = [...(s.writerChanged ? [NOTICE_WRITER] : fresh ? [NOTICE_FRESH] : []),
    sides.length > 1 ? "Both setups use your AI budget." : "Test messages use your AI budget.", NOTICE_HELD];
  return {
    setups: sides.length, total_usd: unknown ? null : sides.reduce((a, x) => a + x.total_usd, 0), sides,
    assumption: ASSUMPTION, notices,
  };
}

function activity(side, sessions) {
  let pending = 0;
  if (side.waits > 0) {
    side.waits -= 1;
    pending = side.memories.length - side.saved;
  } else side.saved = side.memories.length;
  const done = side.saved;
  const unknown = Boolean(S.flags.unknownCost);
  const row = (role, model, cost, ms) => ({ role, model, calls: done, input_tokens: 420 * done, output_tokens: role === "embedding" ? 0 : 60 * done,
    cost_usd: cost === null ? null : cost * done, cost_state: cost === null ? "unknown" : "final", latency_ms: ms });
  const spend = done
    ? [row("reply", side.setup.reply_model_id, 0.000465, 800), row("writer", side.setup.writer_model_id, unknown ? null : 0.000072, 600),
      row("embedding", EMBED, 0.000084, 120)]
    : [];
  // A reply that timed out stays held: its row is unresolved, cost not known (_cost_state in playground_setups.py).
  if (side.held) {
    const reply = spend.find((r) => r.role === "reply");
    const unresolved = { calls: done + 1, cost_usd: null, cost_state: "unknown", input_tokens: null, output_tokens: null };
    if (reply) Object.assign(reply, unresolved);
    else spend.push({ role: "reply", model: side.setup.reply_model_id, latency_ms: null, ...unresolved });
  }
  const anyHeld = sessions.some((x) => x.sides.some((y) => y.held));
  // A partial sum is never shown: one unknown part makes the whole total unknown (_total_usd in playground_setups.py).
  const partUnknown = spend.some((r) => r.cost_usd === null);
  const total = partUnknown ? null : spend.reduce((a, r) => a + r.cost_usd, 0);
  return {
    side: side.side, memories: side.memories.slice(0, done), saves: { pending, failed: 0, completed: done }, spend,
    total_cost_usd: total, total_cost_state: partUnknown ? "unknown" : "final",
    totals: { playground_usd: partUnknown || anyHeld ? null : total, live_usd: 0.0214 },
  };
}

function chat(session, side, body) {
  if (body.turn !== side.turns) return fail(409, "already_answered", "That message was already answered.");
  if (side.side === "b" && take("failSideB")) {
    side.held = true;
    return ok({ reply: null, problem: "The model did not answer in time.", turn: side.turns, models_used: [], latency_ms: 30000, supplied_memories: [] });
  }
  const text = `Sure. About "${body.message}", here is a short answer from ${nameOf(side.setup.reply_model_id)}.`;
  side.turns += 1;
  side.messages.push({ role: "user", text: body.message, at: null }, { role: "assistant", text, at: null });
  side.memories.push({ id: nextId("mem"), text: `Said: ${body.message}`, date: "2026-12-25" });
  side.waits = take("delaySaves") ? 2 : side.waits;
  return ok({
    reply: { status: "done", text, mood: null, turn_id: nextId("t"), tool_calls: [], conversation_id: session.id, message_id: nextId("m") },
    problem: null, turn: side.turns,
    models_used: [{ role: "reply", model: side.setup.reply_model_id }, { role: "writer", model: side.setup.writer_model_id }],
    latency_ms: 1240,
    supplied_memories: side.turns > 1 ? [{ id: side.memories[0].id, text: side.memories[0].text, date: "2026-12-25", score: 0.8 }] : [],
  });
}

function setups(method, id, rest, body) {
  if (legacy(id)) return fail(409, "not_applicable", "This character uses the old memory.");
  const list = S.sessions[id] ?? (S.sessions[id] = []);
  const c = S.live[id];
  if (!rest) {
    if (method === "GET") {
      return ok({
        character: { id, name: S.characters.find((x) => x.id === id).name },
        live: { engine: c.engine, writer_model_id: c.writer_model_id, reply_model_id: c.reply_model_id,
          reply_fallback_chain: c.reply_fallback_chain, embedding: EMBED, config_version: c.config_version, updated_at: S.history[id]?.at(-1)?.at ?? "2026-12-20T16:05:00Z" },
        sessions: list.map(publicSession),
      });
    }
    const s = { id: nextId("sess"), mode: body.mode, created_at: new Date().toISOString(),
      sides: Object.entries(body.setups).map(([k, v]) => newSide(k, v)) };
    list.push(s);
    return ok({ session: publicSession(s), estimate: estimate(s) });
  }
  const [sid, verb, sideName, leaf] = rest.split("/");
  const s = list.find((x) => x.id === sid);
  if (!s) return fail(404, "not_found", "That test no longer exists.");
  if (!verb && method === "DELETE") {
    S.sessions[id] = list.filter((x) => x !== s);
    return ok({ erased: true });
  }
  if (!verb && method === "PATCH") {
    const kept = s.sides[0].setup.writer_model_id === body.setup.writer_model_id;
    s.writerChanged = !kept;
    s.sides = [{ ...newSide("s", body.setup), memories: kept ? s.sides[0].memories : [] }];
    return ok({ session: publicSession(s), memories: kept ? "kept" : "fresh", estimate: estimate(s) });
  }
  if (verb === "reset" || verb === "new-chat") {
    s.sides = s.sides.map((x) => ({ ...newSide(x.side, x.setup), held: x.held, memories: verb === "reset" ? [] : x.memories, saved: verb === "reset" ? 0 : x.saved }));
    return ok({ session: publicSession(s) });
  }
  if (verb === "estimate") return ok(estimate(s));
  const side = s.sides.find((x) => x.side === sideName);
  if (verb === "sides" && side && leaf === "chat") {
    const answer = chat(s, side, body);
    // The answer is saved, then the connection drops before it reaches the browser.
    if (answer.status === 200 && take("loseAnswer") ) return { drop: true };
    return answer;
  }
  if (verb === "sides" && side && leaf === "activity") return ok(activity(side, list));
  return null;
}

// ---- everything else the screens call -----------------------------------------

function createCompanion(body) {
  if (!body.memory_engine_id) return fail(422, "memory_engine_required", "A memory engine is required.");
  if (take("refuseWriter")) {
    return fail(422, "memory_writer_not_allowed", "That writer is not allowed.", { allowed_writers: [{ display_name: "GPT-6 Luna Standard" }] });
  }
  const id = `cccccccc-0000-4000-8000-0000000000${10 + ++S.seq}`;
  const made = companion(id, body.name);
  made.language = body.language ?? "en";
  S.characters.push(made);
  S.live[id] = { ...liveConfig(id), config_version: 1, writer_model_id: body.memory_writer_model_id, reply_model_id: body.reply_model_id };
  S.history[id] = [];
  S.sessions[id] = [];
  return ok(made);
}

const TENANT = "aaaaaaaa-0000-4000-8000-000000000001";
const POLICY = {
  tenant_id: TENANT, policy_version: 2, configured: true, settings_enabled: true, runtime_enabled: true, release_b_rollout_enabled: true,
  allowed_reply_models: ["google/gemini-3.1-flash-lite", "google/gemini-3.8-flash"], allowed_writer_models: ["openai/gpt-6-luna"],
  allowed_engines: ["mem0_oss"], allowed_presets: ["custom"], allow_advanced_timing: false, allow_specialised_writers: false,
  allow_small_talk: false, allow_fallbacks: true, allow_sharing: false, allow_retention_edit: false, allow_unverified_models: false,
  provider_routes: {}, default_funding_source: "anril_managed", credit_fallback_enabled: false, credit_fallback_sources: [],
  daily_limit_usd_pico: 5e12, monthly_limit_usd_pico: 50e12, emergency_allowance_usd_pico: 0, budget_timezone: "UTC",
  alert_thresholds_pct: [80, 95, 100], alert_channels: [], max_retention_memory_days: null, max_retention_chat_days: null,
};

/** Just enough of the operator console to show a client's AI policy. */
function operator(method, path) {
  if (method !== "GET") return null;
  const client = `/api/v1/operator/clients/${TENANT}`;
  if (path === "/api/v1/operator/me") return ok({ is_system_admin: true });
  if (path === "/api/v1/operator/ai-policy/catalog") return ok(CATALOG);
  if (path === `${client}/overview`) {
    return ok({
      tenant: { id: TENANT, name: "Sunrise Tutors", status: "active", enabled_features: [], created_at: "2026-11-01T09:00:00Z" },
      owner: { user_id: null, email: null },
      stats: { total_leads: 0, active_leads: 0, messages_sent_30d: 0, messages_received_30d: 0, team_members: 1, last_activity: null },
    });
  }
  if (path === `${client}/ai-policy`) return ok(POLICY);
  if (path === `${client}/ai-policy/credentials`) return ok({ items: [] });
  if (path === `${client}/memory/stuck`) return fail(409, "not_active", "Not active.");
  return null;
}

function route(method, path, query, body) {
  if (path === "/health") return ok({ status: "ok" });
  if (path === "/api/v1/onboarding/status") return ok({ has_tenant: true, is_system_admin: false });
  if (path === "/api/v1/subscriptions/me") return ok({ status: "active", items: [] });
  if (path === "/api/v1/team/me") {
    return ok({ role: "owner", permissions: [], enabled_features: ["whatsapp", "telecalling"], tenant_name: "Sunrise Tutors" });
  }
  if (path.startsWith("/api/v1/operator/")) return operator(method, path);
  const base = "/api/v1/companions";
  if (path === base) {
    if (method === "POST") return createCompanion(body);
    return ok({ companions: query.get("archived") === "true" ? [] : S.characters });
  }
  if (path === `${base}/config/access`) return ok({ settings_enabled: true });
  if (path === `${base}/config/catalog`) return ok({ ...CATALOG, release_b_rollout_enabled: true });
  if (path === `${base}/config/model-comparison`) {
    return ok({
      models: (CATALOG.models || []).map((m) => ({
        model_id: m.model_id,
        display_name: m.display_name,
        provider: m.provider,
        can_reply: m.can_reply,
        can_write: m.can_write,
        service_tier: m.service_tier ?? null,
        supports_tools: m.supports_tools ?? null,
        supports_structured_output: m.supports_structured_output ?? null,
        supports_streaming: m.supports_streaming ?? null,
        pricing: m.ref_input_usd_per_1m != null && m.ref_output_usd_per_1m != null
          ? { input_usd_per_1m: m.ref_input_usd_per_1m, output_usd_per_1m: m.ref_output_usd_per_1m, source: "catalogue_reference" }
          : null,
        measured_median_latency_ms: null,
        measured_p95_latency_ms: null,
        measured_error_rate: null,
        measured_accuracy: null,
        sample_count: 0,
        evidence_source: null,
        notes: "",
      })),
      pricing_note: "Reference USD per 1M tokens from the server catalogue.",
      accuracy_note: "Accuracy and latency appear only when measured from recorded runs; otherwise shown as Not measured.",
    });
  }
  if (path === `${base}/requests/feedback`) {
    return ok({ feedback: {}, storage_pending: false });
  }
  if (path === `${base}/analytics`) {
    return ok({
      source: "connected_api",
      window: { days: 30, from_date: null, to_date: null },
      total: 0,
      errors: 0,
      success_rate: null,
      median_ms: null,
      p95_ms: null,
      capped: false,
      daily: [],
      measured_requests: 0,
      stage_latency: {},
      failure_codes: {},
      failed_stages: {},
      tokens: { calls: 0, calls_with_usage: 0, input_tokens: null, output_tokens: null, embedding_tokens: null },
      by_agent: [],
      provider_costs_included: false,
      pricing_note: "Raw AI provider costs are managed in the operator console.",
    });
  }
  if (path === `${base}/models`) {
    return ok({ models: CATALOG.models.map((m) => ({ id: m.model_id, label: m.display_name })), default: null });
  }
  if (path === `${base}/test-people`) return ok({ people: [{ external_user_id: "owner-test:u1:self", name: "You", is_you: true }], max: 10 });
  if (path.startsWith(`${base}/test-people/`) && path.endsWith("/app-data")) return ok({ app_data: null, profile_name: null });
  const m = path.match(new RegExp(`^${base}/([^/]+)(?:/(.*))?$`));
  if (!m) return null;
  const [, id, sub = ""] = m;
  const person = S.characters.find((c) => c.id === id);
  if (!person) return null;
  const c = S.live[id];
  if (!sub && method === "GET") return ok(person);
  if (!sub && method === "PATCH") return ok(Object.assign(person, body));
  if (sub.startsWith("test-people/") && sub.endsWith("/memory")) return ok({ level: 1, unread: 0, saves_at: 10 });
  if (sub.startsWith("test-people/") && sub.endsWith("/chat")) return ok({ messages: [] });
  if (sub === "test-chat" && method === "POST") {
    return ok({ status: "done", text: "Old memory answer.", mood: null, turn_id: nextId("t"), tool_calls: [], conversation_id: "old-1",
      message_id: nextId("m"), model: nameOf(body.model ?? person.model), trace: [] });
  }
  if (sub === "config" && method === "GET") return ok({ config: c, effective: effectiveOf(c, legacy(id)) });
  if (sub === "config" && method === "PATCH") {
    const { expected_version, ...patch } = body;
    if (take("changedElsewhere")) commit(id, { reply_model_id: FLASH }, "Character settings", "Arun Kumar");
    if (expected_version !== c.config_version) return fail(409, "config_changed", "These settings were changed by someone else.");
    commit(id, patch, "Character settings");
    return ok({ config: c, effective: effectiveOf(c, false) });
  }
  if (sub.startsWith("playground-setups") && S.flags.playgroundOff) return { status: 404, body: { detail: "Not Found" } };
  if (sub.startsWith("playground-setups")) return setups(method, id, sub.slice("playground-setups".length + 1), body);
  if (sub === "config-changes/review") return ok(review(id, body.proposed));
  if (sub === "config-changes/apply") return apply(id, body.proposed, body.base_version, body.origin === "playground" ? "Playground" : "Character settings");
  if (sub === "config-history") return ok(historyBody(id));
  const h = sub.match(/^config-history\/([^/]+)\/(review|restore)$/);
  if (h) {
    const entry = S.history[id].find((x) => x.id === h[1]);
    if (!entry) return null;
    if (h[2] === "review") {
      const r = review(id, restoreProposal(entry));
      r.notes.push("Only the memory writer, reply model and backup models are restored. Language, how long things are kept and other settings stay as they are now.");
      return ok(r);
    }
    return apply(id, restoreProposal(entry), body.base_version, "Restored");
  }
  return null;
}

function control(method, path, body) {
  if (path === "/__test/reset") {
    reset();
    return ok({});
  }
  if (path === "/__test/flags") {
    Object.assign(S.flags, body);
    return ok(S.flags);
  }
  if (path === "/__test/log") return ok({ calls: S.log, live: S.live });
  if (path === "/__test/health") return ok({});
  return null;
}

const server = http.createServer((req, res) => {
  if (!["127.0.0.1", "::1", "::ffff:127.0.0.1"].includes(req.socket.remoteAddress)) return req.socket.destroy();
  const cors = {
    "Access-Control-Allow-Origin": req.headers.origin ?? "*",
    "Access-Control-Allow-Headers": req.headers["access-control-request-headers"] ?? "*",
    "Access-Control-Allow-Methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
    Connection: "close", // no reused sockets, so the browser never silently re-sends a dropped request
  };
  if (req.method === "OPTIONS") {
    res.writeHead(204, cors);
    return res.end();
  }
  let raw = "";
  req.on("data", (d) => (raw += d));
  req.on("end", () => {
    const url = new URL(req.url, `http://127.0.0.1:${PORT}`);
    const body = raw ? JSON.parse(raw) : {};
    const isControl = url.pathname.startsWith("/__test/");
    let out;
    try {
      out = isControl ? control(req.method, url.pathname, body) : route(req.method, url.pathname, url.searchParams, body);
    } catch (err) {
      console.log("STAND-IN ERROR", url.pathname, err.stack);
      out = { status: 500, body: { detail: "stand-in error" } };
    }
    if (!out) {
      console.log("UNMATCHED", req.method, url.pathname);
      out = { status: 404, body: { detail: "Not Found" } };
      if (!isControl) S.log.push({ method: req.method, path: url.pathname, body, status: 404, unmatched: true });
    } else if (!isControl && url.pathname !== "/health") {
      S.log.push({ method: req.method, path: url.pathname, body, status: out.drop ? 0 : out.status });
    }
    if (out.drop) return req.socket.destroy();
    const send = () => {
      res.writeHead(out.status, { ...cors, "Content-Type": "application/json" });
      res.end(JSON.stringify(out.body));
    };
    // A slow save, so a double click lands while the first one is still on its way.
    if (/\/(apply|restore)$/.test(url.pathname)) return setTimeout(send, 700);
    send();
  });
});

server.listen(PORT, "127.0.0.1", () => console.log(`stand-in API on http://127.0.0.1:${PORT}`));
