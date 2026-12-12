// The AI assistant on the public site: Anril's own agent, in the same chat widget clients use
// (public/companion-widget.js). Visitors have no login, so the backend signs a day's pass for a random id
// (backend/app/companion/site_visitor.py, which also picks the agent and caps the cost).

/** Off until the agent is live and SITE_ASSISTANT_COMPANION_ID is set on the backend. */
export const SITE_ASSISTANT_ON = false;

export const ASSISTANT_LABEL = "Chat with Anril's AI assistant";
export const ASSISTANT_GREETING =
  "Hi! I'm Anril's AI assistant. Ask me anything about Anril, in English, Tamil or Tanglish. I can also help you get a free AI website audit.";

export type VisitorPass = { companion_id: string; user_id: string; exp: number; signature: string };
type Store = Pick<Storage, "getItem" | "setItem" | "removeItem">;

const API_URL = process.env.NEXT_PUBLIC_API_URL || "https://aira-ai-5tfr.onrender.com";
export const PASS_KEY = "anril_assistant_pass";
/** A pass this close to its end is replaced, so it does not run out in the middle of a chat. */
const SPARE_SECONDS = 30 * 60;

function savedPass(store: Store | null, now: number): VisitorPass | null {
  try {
    const pass = JSON.parse(store?.getItem(PASS_KEY) ?? "null") as VisitorPass | null;
    return pass?.signature && pass.exp > now / 1000 + SPARE_SECONDS ? pass : null;
  } catch {
    return null; // storage blocked, or not our JSON
  }
}

export async function fetchPass(): Promise<VisitorPass> {
  const res = await fetch(`${API_URL}/api/v1/companion/widget/site-visitor`, { method: "POST" });
  if (!res.ok) throw new Error(`site assistant: ${res.status}`);
  return res.json() as Promise<VisitorPass>;
}

/** Drops a pass the backend no longer accepts (its key or the agent was changed), so the next one is new. */
export function forgetPass(store: Store | null): void {
  try {
    store?.removeItem(PASS_KEY);
  } catch {
    // Storage blocked: nothing was saved.
  }
}

/** This visitor's saved pass (same chat on every page), or a new one. */
export async function getPass(store: Store | null, fetchNew: () => Promise<VisitorPass> = fetchPass, now = Date.now()): Promise<VisitorPass> {
  const saved = savedPass(store, now);
  if (saved) return saved;
  const pass = await fetchNew();
  try {
    store?.setItem(PASS_KEY, JSON.stringify(pass));
  } catch {
    // Storage blocked: the chat still works on this page.
  }
  return pass;
}
