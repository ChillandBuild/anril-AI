"use client";

import { useEffect, useRef, useState } from "react";
import { API_URL, getAuthHeaders } from "@/lib/api";
import { TestChatShell } from "@/components/chat/TestChatShell";
import { SectionCard } from "./SectionCard";
import {
  INITIAL_SANDBOX_STATE,
  heldAfterFailure,
  holdMessage,
  isWindowed,
  messageForStatus,
  parseSandboxReply,
  resetState,
  submitAction,
  toRequestMessages,
  withReply,
  withUserTurn,
  withoutFailedTurn,
  type SandboxReply,
  type SandboxState,
} from "./testAiraLogic";

interface TestAiraProps {
  /** Server path of the sandbox route: the client route, or the operator route for one client. */
  endpoint: string;
  /** False for a user without knowledge.manage. The box stays visible but disabled. */
  canUse: boolean;
  /** Shown as the inline reason when canUse is false. */
  disabledReason?: string;
  /** Pre-fills the composer when opening Test Aira from another surface. */
  initialQuestion?: string;
  /** Offers the latest unmatched customer question to a knowledge editor. */
  onAddAnswer?: (question: string) => void;
  /** Adds the card title and border when this is not already inside a titled panel. */
  standalone?: boolean;
  /** Classes that size the scrolling transcript. Default keeps the operator console's compact box. */
  heightClass?: string;
  /** Fit the transcript to the screen so the message field is always in view (the Brain page). */
  fitToScreen?: boolean;
}

class SandboxRequestError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SandboxRequestError";
  }
}

async function askAira(endpoint: string, state: SandboxState): Promise<SandboxReply> {
  let res: Response;
  try {
    res = await fetch(`${API_URL}${endpoint}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(await getAuthHeaders()) },
      body: JSON.stringify({ messages: toRequestMessages(state.turns) }),
    });
  } catch {
    throw new SandboxRequestError(messageForStatus(null));
  }
  if (!res.ok) throw new SandboxRequestError(messageForStatus(res.status));
  const reply = parseSandboxReply(await res.json().catch(() => null));
  if (!reply) throw new SandboxRequestError(messageForStatus(500));
  return reply;
}

const DEFAULT_HEIGHT_CLASS = "min-h-24 max-h-[clamp(6rem,calc(65dvh-20rem),18rem)]";
const SUGGESTED_QUESTIONS = [
  "What are your business hours?",
  "How much does it cost?",
  "How can I buy it?",
  "Can I speak to a person?",
] as const;

export function TestAira({
  endpoint,
  canUse,
  disabledReason,
  initialQuestion = "",
  onAddAnswer,
  standalone = false,
  heightClass = DEFAULT_HEIGHT_CLASS,
  fitToScreen = false,
}: TestAiraProps) {
  const [chat, setChat] = useState<SandboxState>(INITIAL_SANDBOX_STATE);
  const [draft, setDraft] = useState(initialQuestion);
  const [pendingId, setPendingId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  // A message sent while Anril is still replying waits here and goes out after the reply.
  const [held, setHeld] = useState<string | null>(null);
  const heldRef = useRef<string | null>(null);
  const latest = useRef(chat);
  const lastInitialQuestion = useRef(initialQuestion);
  const isPending = pendingId !== null;

  useEffect(() => {
    if (lastInitialQuestion.current !== initialQuestion) {
      lastInitialQuestion.current = initialQuestion;
      setDraft(initialQuestion);
    }
  }, [initialQuestion]);

  function update(next: SandboxState): void {
    latest.current = next;
    setChat(next);
  }

  function putHeld(next: string | null): void {
    heldRef.current = next;
    setHeld(next);
  }

  function takeHeld(): string | null {
    const text = heldRef.current;
    putHeld(null);
    return text;
  }

  function submit(): void {
    const action = submitAction(draft, isPending, canUse);
    if (action === "ignore") return;
    setDraft("");
    if (action === "hold") putHeld(holdMessage(heldRef.current, draft));
    else void send(draft.trim());
  }

  async function send(text: string): Promise<void> {
    const sent = withUserTurn(latest.current, text);
    update(sent);
    setError(null);
    setPendingId(sent.requestId);
    try {
      const reply = await askAira(endpoint, sent);
      update(withReply(latest.current, sent.requestId, reply));
    } catch (e) {
      if (latest.current.requestId !== sent.requestId) return;
      update(withoutFailedTurn(latest.current, sent.requestId));
      setDraft(heldAfterFailure(text, takeHeld()));
      setError(e instanceof Error ? e.message : messageForStatus(500));
      return;
    } finally {
      setPendingId((current) => (current === sent.requestId ? null : current));
    }
    const next = takeHeld();
    if (next && latest.current.requestId === sent.requestId) void send(next);
  }

  function reset(): void {
    update(resetState(latest.current));
    setDraft("");
    setError(null);
    setPendingId(null);
    putHeld(null);
  }

  const content = (
    <TestChatShell
      turns={chat.turns}
      isPending={isPending}
      held={held}
      draft={draft}
      onDraft={setDraft}
      onSubmit={submit}
      onReset={reset}
      suggestions={SUGGESTED_QUESTIONS}
      canUse={canUse}
      disabledReason={disabledReason}
      error={error}
      windowed={isWindowed(chat.turns)}
      onAddAnswer={onAddAnswer}
      heightClass={heightClass}
      fitToScreen={fitToScreen}
    />
  );

  if (!standalone) return <div className="min-w-0">{content}</div>;

  return (
    <SectionCard title="Customer conversation" subtitle="Ask a question the way a customer would and see how Anril answers from what you've told it.">
      {content}
    </SectionCard>
  );
}
