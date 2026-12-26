"use client";
import { useState } from "react";
import type { SetupSide, SetupSideState } from "@/lib/playgroundSetupsApi";
import { PromptBox } from "@/components/agents/PlaygroundParts";
import { BTN_PRIMARY, CARD, ErrorNote } from "@/components/agents/ui";
import {
  NOT_KNOWN,
  ROLE_NAMES,
  behindSide,
  costText,
  modelName,
  numText,
  secondsText,
  usdText,
} from "@/components/agents/playgroundSetups";
import { EMPTY_SIDE, type AnswerMeta, type SetupsStore, type SideView, type Snapshot } from "@/components/agents/playgroundSetupsStore";
import { SMALL } from "@/components/agents/PlaygroundSetupPick";
import { cn } from "@/lib/utils";

export const sideTitle = (side: SetupSide) => (side === "s" ? "Test answers" : `Configuration ${side.toUpperCase()}`);

function Meta({ meta, snap }: { meta: AnswerMeta; snap: Snapshot }) {
  return (
    <div className="space-y-1 px-1 text-[11.5px] text-ink-secondary">
      <p>
        {meta.models_used.map((m) => `${ROLE_NAMES[m.role]}: ${modelName(snap.catalog, m.model)}`).join(" · ") || "Models: Not known"}
        {" · "}Reply time {secondsText(meta.latency_ms)}
      </p>
      {meta.memories.length === 0 ? (
        <p>Memories supplied: none</p>
      ) : (
        <details>
          <summary className="cursor-pointer">Memories supplied ({meta.memories.length})</summary>
          <ul className="mt-1 list-disc space-y-0.5 pl-4">
            {meta.memories.map((m) => (
              <li key={m.id}>{m.text}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function Thread({ store, snap, side }: { store: SetupsStore; snap: Snapshot; side: SetupSideState }) {
  const view: SideView = snap.sides[side.side] ?? EMPTY_SIDE;
  const owed = view.pending === null ? store.owed(side.side) : null;
  const waiting = view.pending;
  return (
    <section aria-label={sideTitle(side.side)} className="min-w-0 space-y-2">
      <h4 className="text-[13px] font-semibold text-ink">{sideTitle(side.side)}</h4>
      {!side.usable && <ErrorNote message={`This setup cannot answer. ${side.reasons.join(" ")}`} />}
      <div className="space-y-2" aria-live="polite">
        {side.messages.length === 0 && waiting === null && <p className="text-xs text-ink-muted">No messages yet.</p>}
        {side.messages.map((m, i) =>
          m.role === "user" ? (
            <div key={i} className="ml-auto w-fit max-w-[90%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-primary px-3.5 py-2 text-sm text-white">{m.text}</div>
          ) : (
            <div key={i} className="space-y-1">
              <div className="w-fit max-w-[95%] whitespace-pre-wrap break-words rounded-2xl rounded-bl-md bg-surface-mid px-3.5 py-2 text-sm text-ink">{m.text}</div>
              {view.meta[i] && <Meta meta={view.meta[i]} snap={snap} />}
            </div>
          ),
        )}
        {waiting !== null && (
          <>
            <div className="ml-auto w-fit max-w-[90%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-primary/80 px-3.5 py-2 text-sm text-white">{waiting}</div>
            <p className="text-xs text-ink-muted">Answering…</p>
          </>
        )}
      </div>
      {owed !== null && (
        <div role="alert" className="space-y-1.5 rounded-lg border border-danger/20 bg-danger/5 px-3 py-2 text-[12.5px] text-danger">
          <p>{view.problem ?? "This side has no answer to the last message."}</p>
          <p className="break-words text-ink-secondary">Message: {owed}</p>
          <button type="button" className={SMALL} onClick={() => void store.retry(side.side)}>Try again</button>
        </div>
      )}
    </section>
  );
}

/** One input; the message goes to every side. */
export function SetupChatPanel({ store, snap, language, characterName }: { store: SetupsStore; snap: Snapshot; language: string; characterName: string }) {
  const [text, setText] = useState("");
  const session = snap.session;
  if (!session) return null;
  const compare = session.mode === "compare";
  const stuck = compare && (behindSide(session.sides) !== null || session.sides.some((s) => snap.sides[s.side]?.problem));
  const send = () => {
    if (!text.trim() || !store.canSend()) return;
    void store.send(text, language || undefined);
    setText("");
  };
  return (
    <div className="space-y-3">
      <div className={cn("grid gap-4", compare && "sm:grid-cols-2")}>
        {session.sides.map((s) => (
          <Thread key={s.side} store={store} snap={snap} side={s} />
        ))}
      </div>
      {stuck && <p className="text-xs text-ink-secondary">The next message waits until both sides have answered. To give up on this one, press Start over.</p>}
      <PromptBox
        id="setup-message"
        label="Test message"
        value={text}
        onChange={setText}
        onSubmit={send}
        maxLength={4000}
        placeholder={compare ? "One message goes to A and B…" : `Message ${characterName}…`}
        sendDisabled={!text.trim() || !store.canSend()}
      />
    </div>
  );
}

/** The cost, shown before anything is sent. */
export function EstimatePanel({ store, snap }: { store: SetupsStore; snap: Snapshot }) {
  const e = snap.estimate;
  if (!e) {
    return snap.error ? (
      <button type="button" className={SMALL} onClick={store.retryEstimate}>Work out the cost again</button>
    ) : (
      <p className="text-sm text-ink-muted" role="status">Working out the cost…</p>
    );
  }
  return (
    <section aria-label="Before you start" className={cn(CARD, "space-y-2 text-[13px] max-md:p-3")}>
      <h3 className="text-sm font-semibold text-ink">Before you start</h3>
      <p>Setups to test: <b>{e.setups}</b></p>
      {e.sides.map((s) => (
        <div key={s.side}>
          <p className="font-medium text-ink">{s.side === "s" ? "Models to try" : `Configuration ${s.side.toUpperCase()}: ${usdText(s.total_usd)} per message`}</p>
          <ul className="list-disc pl-5 text-ink-secondary">
            {s.roles.map((r) => (
              <li key={r.role}>{ROLE_NAMES[r.role]}: {modelName(snap.catalog, r.model)}, {usdText(r.estimated_usd)}</li>
            ))}
          </ul>
        </div>
      ))}
      <p>Estimated cost per message: <b>{usdText(e.total_usd)}</b></p>
      <p className="text-ink-secondary">{e.assumption}</p>
      {e.notices.map((n) => (
        <p key={n} className="text-ink-secondary">{n}</p>
      ))}
      <p className="text-ink-secondary">Nothing has been sent yet.</p>
      <button type="button" className={cn(BTN_PRIMARY, "min-h-9")} onClick={store.start}>Start testing</button>
    </section>
  );
}

export function ActivityPanel({ snap, side }: { snap: Snapshot; side: SetupSide }) {
  const view = snap.sides[side] ?? EMPTY_SIDE;
  const a = view.activity;
  return (
    <section aria-label={`Activity: ${sideTitle(side)}`} className={cn(CARD, "min-w-0 space-y-2 text-[12.5px] max-md:p-3")}>
      <h4 className="text-[13px] font-semibold text-ink">{side === "s" ? "Activity" : `Activity ${side.toUpperCase()}`}</h4>
      {view.activityError && <p role="alert" className="text-danger">{view.activityError}</p>}
      {!a ? (
        !view.activityError && <p className="text-ink-muted">Loading…</p>
      ) : (
        <>
          <p>
            Saves waiting: <b>{numText(a.saves.pending)}</b> · Saves failed: <b>{numText(a.saves.failed)}</b> · Saves done: <b>{numText(a.saves.completed)}</b>
          </p>
          <details>
            <summary className="cursor-pointer">Memories saved so far ({a.memories.length})</summary>
            {a.memories.length === 0 ? (
              <p className="mt-1 text-ink-muted">None yet.</p>
            ) : (
              <ul className="mt-1 list-disc space-y-0.5 break-words pl-4">
                {a.memories.map((m) => (
                  <li key={m.id}>{m.text}</li>
                ))}
              </ul>
            )}
          </details>
          <ul className="space-y-1.5">
            {a.spend.map((r) => (
              <li key={`${r.role}-${r.model}`} className="break-words">
                <span className="font-medium text-ink">{r.role === "embedding" ? "Embedding use" : ROLE_NAMES[r.role]}</span> · {r.model ? modelName(snap.catalog, r.model) : NOT_KNOWN}
                <br />
                Calls {numText(r.calls)} · Tokens in {numText(r.input_tokens)} · out {numText(r.output_tokens)} · Cost {costText(r.cost_usd, r.cost_state)}
              </li>
            ))}
          </ul>
          <dl className="border-t border-border-subtle pt-2">
            <div>This setup: <b>{costText(a.total_cost_usd, a.total_cost_state)}</b></div>
            <div>All Playground tests of this character: <b>{usdText(a.totals.playground_usd)}</b></div>
            <div>Live agent, with its ordinary Playground chats: <b>{usdText(a.totals.live_usd)}</b></div>
          </dl>
        </>
      )}
    </section>
  );
}

/** Inspect the latest answer using only data returned by the test APIs. */
export function RunDetails({ snap }: { snap: Snapshot }) {
  const [stage, setStage] = useState<"retrieval" | "extraction" | "prompt" | "reply">("reply");
  const session = snap.session;
  if (!session) return null;
  const stages = [["retrieval", "Retrieval"], ["extraction", "Extraction"], ["prompt", "Prompt handoff"], ["reply", "Later reply"]] as const;
  return (
    <section aria-label="Run details" className={cn(CARD, "space-y-3 max-md:p-3")}>
      <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="text-sm font-semibold text-ink">Run details</h3><span className="text-xs text-ink-secondary">Playground test</span></div>
      <div className="flex flex-wrap gap-1.5" aria-label="Trace stage">
        {stages.map(([value, label]) => <button key={value} type="button" aria-pressed={stage === value} onClick={() => setStage(value)} className={cn(SMALL, stage === value && "border-primary bg-primary/5 text-primary")}>{label}</button>)}
      </div>
      <p className="text-xs text-ink-secondary">{stage === "retrieval" ? "Memories returned for the latest answer." : stage === "extraction" ? "Saved test memories and save status." : stage === "prompt" ? "Information supplied to the reply model." : "Latest answer in this test. Start a new chat to test recall in a later session."}</p>
      <div className={cn("grid gap-3", session.sides.length > 1 && "sm:grid-cols-2")}>
        {session.sides.map((side) => {
          const view = snap.sides[side.side] ?? EMPTY_SIDE;
          let index = side.messages.length - 1;
          while (index >= 0 && side.messages[index].role !== "assistant") index--;
          const answer = index >= 0 ? side.messages[index] : undefined;
          const meta = view.meta[index];
          const activity = view.activity;
          return <article key={side.side} className="min-w-0 space-y-2 rounded-xl border border-border-subtle p-3 text-sm">
            <h4 className="font-semibold text-ink">{sideTitle(side.side)}</h4>
            {stage === "reply" && <p className="whitespace-pre-wrap break-words">{answer?.text ?? "No answer yet."}</p>}
            {stage === "retrieval" && (
              meta ? (
                meta.memories.length ? (
                  <div className="space-y-2">
                    <ul className="space-y-1.5 break-words">
                      {meta.memories.map((m) => (
                        <li key={m.id} className="rounded-lg border border-border-subtle p-2 text-xs">
                          <div className="text-sm text-ink">{m.text}</div>
                          <div className="mt-1 flex flex-wrap items-center gap-1.5">
                            {m.score !== null && (
                              <span className="rounded bg-surface-mid px-1.5 py-0.5 font-mono text-[10px] text-ink-secondary">
                                relevance {m.score}
                              </span>
                            )}
                            <span className="rounded bg-primary/10 px-1.5 py-0.5 text-[10px] font-medium text-primary">
                              Included in prompt
                            </span>
                            {m.referenced && (
                              <span
                                className="rounded bg-success/10 px-1.5 py-0.5 text-[10px] font-medium text-success"
                                title="Lexical overlap hint only — not proof of causal use."
                              >
                                Referenced hint{m.matched_terms?.length ? ` (${m.matched_terms.join(", ")})` : ""}
                              </span>
                            )}
                            {m.categories?.map((cat) => (
                              <span
                                key={cat}
                                className="rounded-full bg-surface-mid px-2 py-0.5 text-[10px] capitalize text-ink-secondary"
                              >
                                {cat.replace(/_/g, " ")}
                              </span>
                            ))}
                          </div>
                        </li>
                      ))}
                    </ul>
                    <p className="text-[11px] text-ink-muted">
                      &ldquo;Referenced hint&rdquo; reflects surface word overlap with the reply only — not proof of causal use.
                    </p>
                  </div>
                ) : (
                  <p>No memories supplied for this answer.</p>
                )
              ) : (
                <p>Retrieval details are not available for this answer.</p>
              )
            )}
            {stage === "extraction" && (activity ? <><p>Saves waiting: {numText(activity.saves.pending)} · failed: {numText(activity.saves.failed)} · done: {numText(activity.saves.completed)}</p><p className="text-xs text-ink-secondary">Individual extraction changes are not available. Saved test memories:</p>{activity.memories.length ? <ul className="list-disc break-words pl-4">{activity.memories.map((m) => <li key={m.id}>{m.text}</li>)}</ul> : <p>None yet.</p>}</> : <p>Save activity is not available yet.</p>)}
            {stage === "prompt" && <><p>The full prompt is not available.</p>{meta && <p>Memories supplied: {meta.memories.length}. See Retrieval for their text.</p>}</>}
            <div className="grid grid-cols-3 gap-2 border-t border-border-subtle pt-2 text-xs">
              <div><span className="block text-ink-secondary">Cost</span><strong>{activity ? costText(activity.total_cost_usd, activity.total_cost_state) : NOT_KNOWN}</strong></div>
              <div><span className="block text-ink-secondary">Tokens</span><strong>{activity && activity.spend.length && activity.spend.every((r) => r.input_tokens !== null && r.output_tokens !== null) ? numText(activity.spend.reduce((n, r) => n + (r.input_tokens ?? 0) + (r.output_tokens ?? 0), 0)) : NOT_KNOWN}</strong></div>
              <div><span className="block text-ink-secondary">Reply time</span><strong>{meta ? secondsText(meta.latency_ms) : NOT_KNOWN}</strong></div>
            </div>
            <p className="text-xs text-ink-muted">Cost and tokens cover this test setup; reply time is for the latest answer.</p>
          </article>;
        })}
      </div>
      <details open><summary className="cursor-pointer text-xs text-ink-secondary">Billing and activity details</summary><div className={cn("mt-2 grid gap-3", session.sides.length > 1 && "sm:grid-cols-2")}>{session.sides.map((side) => <ActivityPanel key={side.side} snap={snap} side={side.side} />)}</div></details>
    </section>
  );
}
