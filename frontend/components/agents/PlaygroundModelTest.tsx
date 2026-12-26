"use client";
import { useEffect, useState, useSyncExternalStore } from "react";
import { Select } from "@/components/ui/Select";
import type { ConfigProposal } from "@/lib/configChangesApi";
import type { SetupSide } from "@/lib/playgroundSetupsApi";
import { ConfigReviewDialog } from "@/components/agents/ConfigReviewDialog";
import { REPLY_LANGUAGES } from "@/components/agents/playground";
import { BTN_PRIMARY, ErrorNote, LoadingRows } from "@/components/agents/ui";
import { isComplete } from "@/components/agents/playgroundSetups";
import { SetupsStore, sidesOf, type Snapshot } from "@/components/agents/playgroundSetupsStore";
import { LivePanel, SMALL, TestPanel } from "@/components/agents/PlaygroundSetupPick";
import { EstimatePanel, RunDetails, SetupChatPanel } from "@/components/agents/PlaygroundSetupChat";
import { cn } from "@/lib/utils";

type PlaygroundTab = "chat" | "add" | "search" | "other";

/**
 * Dedicated Memory Playground modes: Chat, Add Memories (editable turns/JSON),
 * Search Memories (adjustable retrieval/decay filters), and Try other models (A/B compare & apply).
 * Old-memory characters (the server says not_applicable) see only the chat.
 * The chat stays mounted while other tabs are open, so nothing in it is lost.
 */
export function PlaygroundModes({ status, chat, other, add, search, initial = "chat" }: {
  status: Snapshot["status"];
  chat: React.ReactNode;
  other: React.ReactNode;
  add?: React.ReactNode;
  search?: React.ReactNode;
  initial?: PlaygroundTab;
}) {
  const [picked, setPicked] = useState<PlaygroundTab>(initial);
  const [had, setHad] = useState(false);
  useEffect(() => {
    if (status !== "loading") setHad(status === "ready" || status === "error");
  }, [status]);
  // While the next character loads, the tabs stay as they were, so the screen does not jump to Chat and back.
  const two = status === "ready" || status === "error" || (status === "loading" && had);
  const tab: PlaygroundTab = two ? picked : "chat";
  const tabs: [PlaygroundTab, string][] = [
    ["chat", "Chat"],
    ["other", "Try other models"],
    ...(add ? [["add", "Add Memories"] as [PlaygroundTab, string]] : []),
    ...(search ? [["search", "Search Memories"] as [PlaygroundTab, string]] : []),
  ];
  return (
    <>
      {two && (
        <div role="tablist" aria-label="Playground" className="mb-3 flex flex-wrap gap-1.5">
          {tabs.map(([value, label]) => (
            <button
              key={value}
              type="button"
              role="tab"
              id={`pg-tab-${value}`}
              aria-controls={`pg-panel-${value}`}
              aria-selected={tab === value}
              onClick={() => setPicked(value)}
              className={cn(SMALL, tab === value && "border-primary bg-primary/5 text-primary")}
            >
              {label}
            </button>
          ))}
        </div>
      )}
      <div id="pg-panel-chat" hidden={tab !== "chat"}>{chat}</div>
      {two && (
        <div id="pg-panel-other" hidden={tab !== "other"}>{other}</div>
      )}
      {two && add && (
        <div id="pg-panel-add" hidden={tab !== "add"}>{add}</div>
      )}
      {two && search && (
        <div id="pg-panel-search" hidden={tab !== "search"}>{search}</div>
      )}
    </>
  );
}

/** One store per character; leaving drops whatever is still on its way. */
export function useSetups(characterId: string | null) {
  const [store, setStore] = useState<SetupsStore | null>(null);
  useEffect(() => {
    if (!characterId) return;
    const next = new SetupsStore(characterId);
    setStore(next);
    next.open();
    return next.dispose;
  }, [characterId]);
  const mine = store && store.characterId === characterId ? store : null;
  const snap = useSyncExternalStore(
    mine ? mine.subscribe : noSubscribe,
    mine ? mine.get : noSnapshot,
    noSnapshot,
  );
  return { store: mine, snap };
}

const noSubscribe = () => () => {};
const noSnapshot = () => null;

function ReviewButton({ store, side, label, onOpen }: { store: SetupsStore; side: SetupSide; label: string; onOpen: (p: ConfigProposal) => void }) {
  const proposed = store.proposal(side);
  const nothing = Object.keys(proposed).length === 0;
  return (
    <div>
      <button type="button" className={cn(BTN_PRIMARY, "min-h-9")} disabled={nothing} onClick={() => onOpen(proposed)}>
        {label}
      </button>
      {nothing && <p className="mt-1 text-xs text-ink-muted">Nothing differs from your live agent.</p>}
    </div>
  );
}

/** "Try other models": pick, see the cost, chat, and only then review a change to the live character. */
export function PlaygroundSetupsView({ store, snap, language: characterLanguage }: { store: SetupsStore; snap: Snapshot; language: string }) {
  const [replyLanguage, setReplyLanguage] = useState("");
  const [review, setReview] = useState<ConfigProposal | null>(null);
  const [confirmReset, setConfirmReset] = useState(false);

  if (snap.status === "loading") return <LoadingRows />;
  if (snap.status === "error") return <ErrorNote message={snap.loadError ?? "Could not load."} onRetry={() => void store.load()} />;
  if (snap.status !== "ready" || !snap.live) return null;

  const { session, mode, started, busy } = snap;
  const compare = mode === "compare";
  const complete = sidesOf(mode).every((s) => isComplete(snap.drafts[s], snap.allowFallbacks));
  const changed = !!session && sidesOf(mode).some((s) => store.changed(s));

  return (
    <div className="space-y-4">
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
        <div className="min-w-0"><LivePanel snap={snap} live={snap.live} /></div>
        <div className="min-w-0">
          <TestPanel store={store} snap={snap} language={characterLanguage}>
            {!session && (
              <div className="mt-3">
                <button type="button" className={cn(BTN_PRIMARY, "min-h-9")} disabled={!complete || !!busy} onClick={() => void store.prepare()}>
                  {busy === "prepare" ? "Working…" : "See the cost"}
                </button>
                {!complete && <p className="mt-1 text-xs text-ink-muted">Choose every box first. No AI call is made until you send a message.</p>}
              </div>
            )}
            {changed && !compare && (
              <div className="mt-3">
                <button type="button" className={cn(BTN_PRIMARY, "min-h-9")} disabled={!!busy} onClick={() => void store.change()}>
                  Use this setup in the test
                </button>
              </div>
            )}
            {changed && compare && (
              <div className="mt-3 space-y-1.5">
                <p className="text-xs text-ink-secondary">Changing a setup in Compare needs Start over. This erases this test&apos;s chats and memories. Live data is not touched.</p>
                <button type="button" className={SMALL} disabled={!!busy} onClick={() => void store.restartCompare()}>
                  Start over with these setups
                </button>
              </div>
            )}
          </TestPanel>
        </div>
      </div>

      {snap.error && <ErrorNote message={snap.error} />}
      {snap.note && <p role="status" className="rounded-lg bg-surface-mid px-3 py-2 text-[13px] text-ink">{snap.note}</p>}

      {session && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            {started && (
              <>
                <button type="button" className={SMALL} disabled={!!busy} onClick={() => void store.newChat()}>New chat</button>
                <button type="button" className={SMALL} disabled={!!busy} onClick={() => setConfirmReset(true)}>Start over</button>
              </>
            )}
            <button type="button" className={SMALL} disabled={!!busy} onClick={() => void store.endTest()}>End test</button>
            {started && (
              <Select size="sm" aria-label="Reply language" className="h-8 w-auto rounded-lg" value={replyLanguage} onChange={setReplyLanguage} options={REPLY_LANGUAGES} />
            )}
          </div>
          {started && <p className="text-xs text-ink-muted">New chat keeps test memories. Start over erases them.</p>}
          {confirmReset && (
            <div role="alertdialog" aria-label="Start over?" className="space-y-2 rounded-xl border border-amber-200 bg-amber-50 p-3 text-[13px] text-amber-900">
              <p>Start over erases this test&apos;s chats and memories. Live data is not touched.</p>
              <div className="flex flex-wrap gap-2">
                <button type="button" className={SMALL} onClick={() => setConfirmReset(false)}>Cancel</button>
                <button type="button" className={cn(BTN_PRIMARY, "min-h-8")} onClick={() => { setConfirmReset(false); void store.startOver(); }}>
                  Yes, start over
                </button>
              </div>
            </div>
          )}

          {started ? (
            <>
              <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,0.85fr)_minmax(0,1.3fr)]">
                <section aria-label="Test conversation" className="min-w-0 space-y-3 rounded-xl border border-border-subtle p-3">
                  <h3 className="text-sm font-semibold text-ink">Test conversation</h3>
                  <SetupChatPanel key={session.id} store={store} snap={snap} language={replyLanguage} characterName={snap.characterName} />
                </section>
                <RunDetails snap={snap} />
              </div>
              {snap.pollStopped && (
                <p className="text-xs text-ink-secondary">
                  Saves are still waiting. <button type="button" className={SMALL} onClick={store.refreshActivity}>Refresh</button>
                </p>
              )}
            </>
          ) : (
            <EstimatePanel store={store} snap={snap} />
          )}

          <div className="flex flex-wrap gap-4">
            {session.sides.map((s) => (
              <ReviewButton
                key={s.side}
                store={store}
                side={s.side}
                label={s.side === "s" ? "Review live changes" : `Review Configuration ${s.side.toUpperCase()}`}
                onOpen={setReview}
              />
            ))}
          </div>
        </>
      )}

      {review && (
        <ConfigReviewDialog
          characterId={store.characterId}
          characterName={snap.characterName}
          kind="apply"
          load={() => store.review(review)}
          confirm={(r) => store.apply(review, r)}
          onClose={() => {
            setReview(null);
            void store.reload();   // a save whose answer was lost still shows as live
          }}
          onDone={(applied) => {
            setReview(null);
            void store.applied(applied);
          }}
        />
      )}
    </div>
  );
}
