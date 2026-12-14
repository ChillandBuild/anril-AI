import type { SawMessage } from "@/components/brain/whatAiraSaw";
import { relTime } from "@/lib/operator";

/** Anril's own replies to pick from, newest first. The server sends them oldest first. */
export function replyChoices(messages: readonly SawMessage[]): { value: string; text: string; label: string }[] {
  return messages
    .filter((m): m is SawMessage & { id: string } => m.is_ai && m.direction === "outbound" && !!m.id)
    .map((m) => {
      const text = m.text.trim().replace(/\s+/g, " ").slice(0, 70) || "(no text)";
      return { value: m.id, text, label: `${text} · ${relTime(m.at)}` };
    })
    .reverse();
}
