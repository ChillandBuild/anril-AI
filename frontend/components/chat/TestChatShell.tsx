"use client";

import { useEffect, useId, useRef, type ReactNode } from "react";
import { Loader2, RotateCcw, Send } from "lucide-react";
import { cn } from "@/lib/utils";
import { fitChatHeight } from "./fitChatHeight";
import {
  MAX_MESSAGE_CHARS,
  situationsModeLabel,
  submitAction,
  usedLine,
  type SandboxTurn,
} from "../brain/testAiraLogic";

export interface TestChatShellProps {
  turns: SandboxTurn[];
  isPending: boolean;
  /** A message typed while Anril is still replying; it goes out after the reply. */
  held: string | null;
  draft: string;
  onDraft: (value: string) => void;
  onSubmit: () => void;
  onReset: () => void;
  suggestions: readonly string[];
  canUse: boolean;
  disabledReason?: string;
  error: string | null;
  /** True once the chat is longer than the 20 messages Anril remembers. */
  windowed: boolean;
  /** Extra content under a turn (after the used line). */
  renderTurnExtras?: (turn: SandboxTurn, index: number) => ReactNode;
  /** Shown only under the last reply, with the customer question that led to it. */
  onAddAnswer?: (question: string) => void;
  /** Classes that size the transcript (height, min-height). Scrolls inside. */
  heightClass?: string;
  /** Size the transcript from the real space left on screen, so the message field is always in view. */
  fitToScreen?: boolean;
}

const BUBBLE_BASE = "max-w-[85%] min-w-0 break-words whitespace-pre-wrap px-3.5 py-2 font-body text-sm";
const USER_BUBBLE = "rounded-2xl rounded-br-md bg-primary text-white";
const REPLY_BUBBLE = "rounded-2xl rounded-bl-md bg-surface-mid text-ink";
const BUTTON_CLASS =
  "inline-flex min-h-10 items-center justify-center gap-1.5 rounded-xl px-4 font-label text-sm font-bold transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40 disabled:cursor-not-allowed disabled:opacity-50";
const FIT_MIN_PX = 224;
const FIT_RESERVE_PX = 24;
// Below the lg breakpoint a fixed bottom nav (about 4rem) covers the bottom of the screen.
const MOBILE_NAV_PX = 72;
const DEFAULT_HEIGHT = "min-h-24 max-h-[clamp(6rem,calc(65dvh-20rem),18rem)]";

/** The question the last reply answered: the newest customer turn before it. */
function lastQuestion(turns: readonly SandboxTurn[], index: number): string | undefined {
  return [...turns.slice(0, index)].reverse().find((t) => t.role === "user")?.content;
}

function WhyThisAnswer({ turn }: { turn: SandboxTurn }) {
  const cards = turn.situations ?? [];
  if (cards.length === 0) return null;
  const mode = turn.situationsMode ? situationsModeLabel(turn.situationsMode) : "";
  return (
    <details className="max-w-full rounded-lg border border-border bg-white px-3 py-2">
      <summary className="cursor-pointer font-label text-[11px] font-bold text-ink-secondary">
        Why this answer{mode ? ` (${mode})` : ""}
      </summary>
      <ul className="mt-1 space-y-1">
        {cards.map((card, cardIndex) => (
          <li key={cardIndex} className="break-words font-body text-xs text-ink">
            <span className="font-semibold">{card.when}</span>
            <span className="text-ink-muted"> → </span>
            <span className="text-ink-secondary">{card.do}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}

export function TestChatShell({
  turns,
  isPending,
  held,
  draft,
  onDraft,
  onSubmit,
  onReset,
  suggestions,
  canUse,
  disabledReason,
  error,
  windowed,
  renderTurnExtras,
  onAddAnswer,
  heightClass = DEFAULT_HEIGHT,
  fitToScreen = false,
}: TestChatShellProps) {
  const transcriptRef = useRef<HTMLDivElement>(null);
  const reasonId = useId();
  const noteId = useId();

  useEffect(() => {
    const transcript = transcriptRef.current;
    if (transcript) transcript.scrollTop = transcript.scrollHeight;
  }, [turns, isPending, held]);

  // The tab panel is display:none while another tab is open, which resets the scroll. Jump back to the
  // newest message when the transcript becomes visible again.
  useEffect(() => {
    const transcript = transcriptRef.current;
    if (!transcript || typeof ResizeObserver === "undefined") return;
    let wasHidden = transcript.clientHeight === 0;
    const observer = new ResizeObserver(() => {
      const hidden = transcript.clientHeight === 0;
      if (wasHidden && !hidden) transcript.scrollTop = transcript.scrollHeight;
      wasHidden = hidden;
    });
    observer.observe(transcript);
    return () => observer.disconnect();
  }, []);

  // Fit the transcript to the screen: measure what sits above it and below it, then give it the rest.
  // Re-measured on resize and when the content around it changes size (a long error, a wrapped note).
  useEffect(() => {
    const transcript = transcriptRef.current;
    const container = transcript?.parentElement;
    if (!fitToScreen || !transcript || !container) return;
    const fit = () => {
      const t = transcript.getBoundingClientRect();
      const below = container.getBoundingClientRect().bottom - t.bottom;
      const reserve = FIT_RESERVE_PX + (window.innerWidth < 1024 ? MOBILE_NAV_PX : 0);
      const height = fitChatHeight({
        viewportHeight: window.innerHeight,
        transcriptTop: t.top + window.scrollY,
        belowHeight: below,
        reserve,
        min: FIT_MIN_PX,
      });
      transcript.style.height = `${height}px`;
    };
    fit();
    window.addEventListener("resize", fit);
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(fit);
    observer?.observe(container);
    return () => {
      window.removeEventListener("resize", fit);
      observer?.disconnect();
      transcript.style.height = "";
    };
  }, [fitToScreen]);

  return (
    <>
      <p id={noteId} className="rounded-xl bg-surface-low px-3 py-2 font-body text-xs text-ink-secondary">
        Answers only. This test cannot take payments, make bookings, contact a person, or send messages. Nothing is saved.
        {windowed && " Anril only remembers the latest 20 messages of this test."}
      </p>

      <div className="mt-3 flex flex-wrap gap-2" aria-label="Suggested questions">
        {suggestions.map((question) => (
          <button
            key={question}
            type="button"
            disabled={!canUse}
            onClick={() => onDraft(question)}
            className="min-h-10 rounded-full border border-border bg-white px-3 py-1.5 font-label text-xs font-semibold text-ink-secondary transition hover:border-primary/40 hover:text-primary disabled:cursor-not-allowed disabled:opacity-50"
          >
            {question}
          </button>
        ))}
      </div>

      <div
        ref={transcriptRef}
        className={cn(
          "mt-3 flex flex-col gap-2 overflow-y-auto overscroll-contain rounded-xl border border-border-subtle bg-white p-3",
          fitToScreen ? "min-h-56" : heightClass,
        )}
        aria-live="polite"
      >
        {turns.length === 0 && (
          <p className="font-body text-sm text-ink-muted">No messages yet. Try &ldquo;What are your timings?&rdquo;</p>
        )}
        {turns.map((turn, index) => {
          const isUser = turn.role === "user";
          const isLast = index === turns.length - 1;
          const question = !isUser && isLast ? lastQuestion(turns, index) : undefined;
          return (
            <div key={index} className={cn("flex flex-col gap-1", isUser ? "items-end" : "items-start")}>
              <div className={cn(BUBBLE_BASE, isUser ? USER_BUBBLE : REPLY_BUBBLE)}>{turn.content}</div>
              {!isUser && (
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-label text-[10px] text-ink-muted">{usedLine(turn)}</span>
                  {question && onAddAnswer && (
                    <button
                      type="button"
                      onClick={() => onAddAnswer(question)}
                      className="font-label text-[10px] font-bold text-primary hover:underline"
                    >
                      Improve this answer
                    </button>
                  )}
                </div>
              )}
              {!isUser && <WhyThisAnswer turn={turn} />}
              {renderTurnExtras?.(turn, index)}
            </div>
          );
        })}
        {isPending && (
          <p className="flex items-center gap-1.5 font-body text-xs text-ink-secondary" role="status">
            <Loader2 size={12} className="animate-spin" aria-hidden /> Anril is typing
          </p>
        )}
        {held && (
          <div className="flex flex-col items-end gap-1">
            <div className={cn(BUBBLE_BASE, "rounded-2xl rounded-br-md border border-dashed border-primary/40 bg-primary-50 text-ink")}>
              {held}
            </div>
            <span className="font-label text-[10px] text-ink-muted">Sends when Anril finishes replying</span>
          </div>
        )}
      </div>

      {error && (
        <p role="alert" className="mt-3 rounded-xl border border-rose-200 bg-rose-50/60 px-3 py-2 font-body text-sm text-ink">
          {error}
        </p>
      )}

      <form
        className="mt-3 flex flex-col gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          onSubmit();
        }}
      >
        <label htmlFor={`${reasonId}-input`} className="sr-only">
          Message to Anril
        </label>
        <textarea
          id={`${reasonId}-input`}
          value={draft}
          onChange={(event) => onDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              onSubmit();
            }
          }}
          rows={2}
          maxLength={MAX_MESSAGE_CHARS}
          disabled={!canUse}
          aria-describedby={canUse ? noteId : reasonId}
          placeholder="Type a customer message"
          className="w-full resize-none rounded-xl border border-border bg-white px-3 py-2 font-body text-sm text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40 disabled:cursor-not-allowed disabled:bg-surface-mid disabled:opacity-60"
        />
        {draft.length > MAX_MESSAGE_CHARS && (
          <p role="status" className="font-body text-xs text-warning">
            Shorten this question to {MAX_MESSAGE_CHARS} characters before sending ({draft.length} entered).
          </p>
        )}
        {!canUse && (
          <p id={reasonId} className="font-body text-xs text-ink-secondary">
            {disabledReason}
          </p>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="submit"
            disabled={submitAction(draft, isPending, canUse) === "ignore"}
            aria-describedby={canUse ? undefined : reasonId}
            className={cn(BUTTON_CLASS, "bg-primary text-white hover:bg-primary-dark")}
          >
            <Send size={14} aria-hidden /> Send
          </button>
          <button
            type="button"
            onClick={onReset}
            disabled={turns.length === 0 && !isPending && draft === "" && error === null && held === null}
            className={cn(BUTTON_CLASS, "border border-border bg-white text-ink hover:border-primary/40")}
          >
            <RotateCcw size={14} aria-hidden /> Start over
          </button>
        </div>
      </form>
    </>
  );
}
