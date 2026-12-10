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

/** Display order (Prem, 2026-12-10): name, @username, phone, else the WhatsApp ID; then the channel fallback. */
function candidates(lead: LabelLead): string[] {
  const out: string[] = [];
  const name = lead.name?.trim();
  if (name) out.push(name);
  if (lead.wa_username) out.push(`@${lead.wa_username}`);
  if (lead.phone) out.push(formatPhone(lead.phone));
  // The raw WhatsApp ID only when nothing else is known: never a second line under a name or phone.
  if (lead.wa_user_id && out.length === 0) out.push(lead.wa_user_id);
  if (lead.source === "telegram" && lead.tg_username) out.push(`@${lead.tg_username}`);
  if (lead.source === "instagram") out.push(lead.ig_user_id ? `@${lead.ig_user_id}` : "Instagram user");
  if (lead.source === "facebook") out.push(lead.fb_user_id || "Facebook user");
  if (lead.source === "telegram") out.push("Telegram user");
  return out.filter((v, i) => out.indexOf(v) === i);
}

/** Main line for a lead: the first thing we know about them. */
export function leadLabel(lead: LabelLead): string {
  return candidates(lead)[0] ?? "Unknown";
}

/** Second line: the next thing in the same order, or "" when nothing is left. */
export function leadSubLabel(lead: LabelLead): string {
  return candidates(lead)[1] ?? "";
}
