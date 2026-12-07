/** Pure helpers for the Test Aira chat box. Limits mirror the backend (services/brain_sandbox.py). */

export const MAX_TURNS = 20;
export const MAX_MESSAGE_CHARS = 1000;
export const NEEDS_MANAGE_REASON = "Needs manage access: ask the owner to let you manage the Knowledge Base.";

export type SandboxRole = "user" | "assistant";

/** A situation card that went into the reply: WHEN the customer's situation, DO what Anril does. */
export interface SituationUsed {
  when: string;
  do: string;
}

/** How the cards were chosen: all of them, or the best matches (by meaning, or by shared words). */
export type SituationsMode = "all" | "semantic" | "keyword" | "";

export interface SandboxTurn {
  role: SandboxRole;
  content: string;
  /** Only on assistant turns: whether Aira found matching knowledge for the question. */
  knowledgeUsed?: boolean;
  /** Only on assistant turns: the situation cards used for this reply. */
  situations?: SituationUsed[];
  situationsMode?: SituationsMode;
}

export interface SandboxReply {
  reply: string;
  knowledgeUsed: boolean;
  situations: SituationUsed[];
  situationsMode: SituationsMode;
}

/** "all cards" or "best matches" (empty when no cards were used). */
export function situationsModeLabel(mode: SituationsMode): string {
  if (mode === "all") return "all cards";
  if (mode === "semantic" || mode === "keyword") return "best matches";
  return "";
}

/** One line under each reply: did uploaded knowledge feed it? Empty for the customer's own turns. */
export function usedLine(turn: SandboxTurn): string {
  if (turn.role !== "assistant") return "";
  return turn.knowledgeUsed
    ? "Used: uploaded knowledge"
    : "No uploaded knowledge matched. Business settings may still shape this answer.";
}

function parseSituations(raw: unknown): SituationUsed[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((entry): SituationUsed[] => {
    if (typeof entry !== "object" || entry === null) return [];
    const { when, do: doText } = entry as Record<string, unknown>;
    return typeof when === "string" && typeof doText === "string" ? [{ when, do: doText }] : [];
  });
}

const STATUS_MESSAGES: Record<number, string> = {
  409: "Anril's reply model isn't set up for this business. Ask the Anril team to set it up.",
  429: "That's a lot of test messages. Please wait a few minutes and try again.",
  503: "Test Anril is switched off right now.",
  403: "You need manage access to the Knowledge Base to test Anril.",
  422: "That message can't be sent. Keep it under 1000 characters.",
};
const GENERIC_ERROR = "Anril couldn't answer just now. Please try again.";
const NETWORK_ERROR = "Couldn't reach the server. Please try again.";

export function messageForStatus(status: number | null): string {
  if (status === null) return NETWORK_ERROR;
  return STATUS_MESSAGES[status] ?? GENERIC_ERROR;
}

export function canSend(draft: string, isPending: boolean, canUse: boolean): boolean {
  return canUse && !isPending && draft.trim().length > 0 && draft.length <= MAX_MESSAGE_CHARS;
}

/** What Enter or Send does. While Anril is still replying, the message is held and goes out after
 *  the reply (sending at once would throw that reply away), so nothing typed is lost. */
export function submitAction(draft: string, isPending: boolean, canUse: boolean): "send" | "hold" | "ignore" {
  if (!canSend(draft, false, canUse)) return "ignore";
  return isPending ? "hold" : "send";
}

/** A second message typed during the same reply joins the held one, like a customer sending two lines. */
export function holdMessage(held: string | null, text: string): string {
  return held ? `${held}\n${text.trim()}` : text.trim();
}

/** When a send fails, its text goes back in the box, with anything held after it, so neither is lost. */
export function heldAfterFailure(failed: string, held: string | null): string {
  return held ? `${failed}\n${held}` : failed;
}

/** What goes to the server: the newest turns only (the server accepts at most MAX_TURNS), roles and text only. */
export function toRequestMessages(turns: readonly SandboxTurn[]): { role: SandboxRole; content: string }[] {
  return turns.slice(-MAX_TURNS).map(({ role, content }) => ({ role, content }));
}

export function isWindowed(turns: readonly SandboxTurn[]): boolean {
  return turns.length > MAX_TURNS;
}

export function parseSandboxReply(body: unknown): SandboxReply | null {
  if (typeof body !== "object" || body === null) return null;
  const b = body as Record<string, unknown>;
  if (typeof b.reply !== "string" || b.reply.trim() === "") return null;
  const mode = b.situations_mode;
  return {
    reply: b.reply,
    knowledgeUsed: b.knowledge_used === true,
    situations: parseSituations(b.situations),
    situationsMode: mode === "all" || mode === "semantic" || mode === "keyword" ? mode : "",
  };
}

export interface SandboxState {
  turns: SandboxTurn[];
  /** Bumps on every send and reset; a reply for an older value is dropped. */
  requestId: number;
}

export const INITIAL_SANDBOX_STATE: SandboxState = { turns: [], requestId: 0 };

export function withUserTurn(state: SandboxState, text: string): SandboxState {
  return { turns: [...state.turns, { role: "user", content: text }], requestId: state.requestId + 1 };
}

/** Adds Aira's reply only if no newer send or reset happened since `requestId` was issued. */
export function withReply(state: SandboxState, requestId: number, reply: SandboxReply): SandboxState {
  if (requestId !== state.requestId) return state;
  return {
    ...state,
    turns: [
      ...state.turns,
      {
        role: "assistant",
        content: reply.reply,
        knowledgeUsed: reply.knowledgeUsed,
        situations: reply.situations,
        situationsMode: reply.situationsMode,
      },
    ],
  };
}

/** A failed send takes its user turn back off, so the person can edit and retry. */
export function withoutFailedTurn(state: SandboxState, requestId: number): SandboxState {
  if (requestId !== state.requestId) return state;
  return { ...state, turns: state.turns.slice(0, -1) };
}

export function resetState(state: SandboxState): SandboxState {
  return { turns: [], requestId: state.requestId + 1 };
}
