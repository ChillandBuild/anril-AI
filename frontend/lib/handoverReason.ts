/** One short, fixed label for why a chat was passed to a person. The stored reason (the AI's own
 *  sentence or a fixed code string) is never changed: the label is mapped at display time and the
 *  original text goes under a "Details" fold. */
export const FALLBACK_HANDOVER_LABEL = "Needs a person";

const EXACT: Record<string, string> = {
  "User requested a human agent": "Wants a person",
  "Customer tapped Talk to us": "Wants a person",
  "Lead says they paid, asks about payment status, or wants a refund": "Says they paid / refund",
  "Paid twice: refund needed": "Says they paid / refund",
  "Anril had no answer for the customer twice in a row": "No answer twice",
  "Customer is angry or complaining": "Angry or upset",
  "AI failed to generate a response": "Anril AI couldn't reply",
  "AI gave a generic fallback reply": "Asked something not in your info",
  "AI indicated team will follow up": "Asked something not in your info",
  "Anril told the customer it is checking with the team": "Asked something not in your info",
  "Aira told the customer it is checking with the team": "Asked something not in your info",
  // No fixed label fits these: kept in plain words.
  "User repeated the same question": "Customer repeated a question",
  "Big or bulk order": "Big or bulk order",
  "Customer sent a photo": "Customer sent a photo",
  "Customer sent a file for the team": "Customer sent a file",
};

const PARTNERSHIP_JOB = /\b(recruit\w*|hiring|job|jobs|career|vacanc\w*|employ\w*|partner\w*|collaborat\w*|internship)\b/i;
const WANTS_PERSON = /\b(human|real person|talk to (a |the )?(person|someone|owner)|speak (to|with))\b/i;

export function handoverReasonLabel(reason: string | null | undefined): string {
  const text = (reason ?? "").trim();
  if (!text) return FALLBACK_HANDOVER_LABEL;
  if (EXACT[text]) return EXACT[text];
  if (text.toLowerCase().startsWith("payment link could not be created")) return "Payment link failed";
  if (PARTNERSHIP_JOB.test(text)) return "Partnership / job request";
  if (WANTS_PERSON.test(text)) return "Wants a person";
  return FALLBACK_HANDOVER_LABEL;
}

/** The original text is worth a "Details" fold only when the label does not already say it. */
export function handoverReasonDetails(reason: string | null | undefined): string | null {
  const text = (reason ?? "").trim();
  return text && text !== handoverReasonLabel(text) ? text : null;
}
