import { formatPhone } from "@/lib/utils";

type LabelLead = {
  name?: string | null;
  phone?: string | null;
  source?: string | null;
  wa_user_id?: string | null;
  wa_username?: string | null;
  tg_username?: string | null;
  ig_user_id?: string | null;
  fb_user_id?: string | null;
};

/** Display order (Prem, 2026-12-11): name, @username, phone, then the WhatsApp ID; then the channel fallback. */
function candidates(lead: LabelLead): string[] {
  const out: string[] = [];
  const name = lead.name?.trim();
  if (name) out.push(name);
  if (lead.wa_username) out.push(`@${lead.wa_username}`);
  if (lead.phone) out.push(formatPhone(lead.phone));
  // The raw WhatsApp ID never shows next to a name or a phone; under a lone @username it does.
  if (lead.wa_user_id && !name && !lead.phone) out.push(lead.wa_user_id);
  if (lead.source === "telegram" && lead.tg_username) out.push(`@${lead.tg_username}`);
  if (lead.source === "instagram") out.push(lead.ig_user_id ? `@${lead.ig_user_id}` : "Instagram user");
  if (lead.source === "facebook") out.push(lead.fb_user_id || "Facebook user");
  if (lead.source === "telegram") out.push("Telegram user");
  return out.filter((v, i) => out.indexOf(v) === i);
}

/** Main line for a lead: the first thing we know about them. */
export function leadLabel(lead: LabelLead): string {
  return leadLabelOr(lead, "Unknown");
}

/** leadLabel with the caller's own word for "nothing known" (an order with no customer is a "Walk-in"). */
export function leadLabelOr(lead: LabelLead, fallback: string): string {
  return candidates(lead)[0] ?? fallback;
}

/** Second line: the phone when it isn't already the main line, else the next thing in the same order. */
export function leadSubLabel(lead: LabelLead): string {
  const all = candidates(lead);
  const phone = lead.phone ? formatPhone(lead.phone) : "";
  if (phone && all[0] !== phone) return phone;
  return all[1] ?? "";
}
