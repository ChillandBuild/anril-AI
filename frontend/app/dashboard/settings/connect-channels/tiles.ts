import type { MarketplaceStatus } from "@/lib/api";
import { isChannelConfigured, CHANNELS, razorpayOAuthAccount, resolveConnectionSource } from "./channels";
import type { Setting, WebhookHealth } from "./channels";
import { timeAgo } from "./ui";

/** What a tile is doing. Six states that never contradict their own detail line.
 * "elsewhere": the other WhatsApp row while the number is connected the other way. */
export type ChannelState = "receiving" | "waiting" | "synced" | "attention" | "off" | "elsewhere";

export type TileId = "whatsapp" | "whatsapp_coexistence" | "instagram" | "facebook" | "telegram" | "meta_ads" | "indiamart" | "justdial" | "razorpay";
export type TileGroup = "chat" | "leads" | "payments";

export type TileStatus = { state: ChannelState; label: string; detail: string };

export const TILE_GROUPS: Array<{ id: TileGroup; label: string; hint: string; ids: TileId[] }> = [
  { id: "chat", label: "Chat channels", hint: "Where customers message you", ids: ["whatsapp", "whatsapp_coexistence", "instagram", "facebook", "telegram"] },
  { id: "leads", label: "Lead sources", hint: "Where new enquiries come from", ids: ["meta_ads", "indiamart", "justdial"] },
  { id: "payments", label: "Payments", hint: "How customers pay you", ids: ["razorpay"] },
];

export const TILE_NAME: Record<TileId, string> = {
  whatsapp: "WhatsApp Business",
  whatsapp_coexistence: "WhatsApp Coexistence",
  instagram: "Instagram DM",
  facebook: "Facebook Messenger",
  telegram: "Telegram",
  meta_ads: "Meta Ads",
  indiamart: "IndiaMART",
  justdial: "JustDial",
  razorpay: "Razorpay",
};

export const IDLE_DETAIL: Record<TileId, string> = {
  whatsapp: "WhatsApp only · your number moves to Anril",
  whatsapp_coexistence: "WhatsApp only · your phone app keeps working",
  instagram: "Reply to Instagram DMs in Anril",
  facebook: "Reply to Messenger chats in Anril",
  telegram: "Reply to Telegram chats in Anril",
  meta_ads: "Click-to-WhatsApp ad performance",
  indiamart: "Enquiries land in Leads",
  justdial: "Enquiries land in Leads",
  razorpay: "Take payments inside chats · no Razorpay account? You can make one on the next screen",
};

/** Razorpay's review of the connected account, from its account.* webhooks (services/razorpay_oauth.py):
 * "activated", "under_review", "needs_clarification", "suspended" or "rejected". Missing until Razorpay
 * sends one: an account that was already live when it connected never gets one. */
export const RAZORPAY_ACCOUNT_STATUS_KEY = "razorpay_oauth_account_status";

/** The Razorpay row's status, given Razorpay's review of the account (null = no word from Razorpay). */
export function razorpayStatus(accountStatus: string | null): TileStatus {
  switch (accountStatus) {
    case "under_review":
      return { state: "waiting", label: "Under review", detail: "Razorpay is checking your documents · payments start once approved" };
    case "needs_clarification":
      return { state: "attention", label: "Needs documents", detail: "Razorpay needs more details · open your Razorpay dashboard" };
    case "suspended":
      return { state: "attention", label: "Suspended", detail: "Razorpay paused your account · payments are stopped" };
    case "rejected":
      return { state: "attention", label: "Not approved", detail: "Razorpay didn't approve your account · contact Razorpay" };
    default: // "activated", or no word from Razorpay (an account already live when it connected)
      return { state: "synced", label: "Connected", detail: "Accepts in-chat payments" };
  }
}

/** A stored setting value, or null when the row is missing or never set. */
export function settingValue(settings: Setting[], key: string): string | null {
  const row = settings.find(s => s.key === key);
  if (!row?.is_set) return null;
  const value = row.display_value;
  return value && value !== "Not set" ? value : null;
}

/** Status of a channel kept in the settings table (Meta channels, Telegram, Razorpay). */
export function channelStatus(channelId: string, settings: Setting[], health: WebhookHealth | null): TileStatus {
  const channel = CHANNELS.find(c => c.id === channelId);
  if (!channel || !isChannelConfigured(channel, settings)) {
    return { state: "off", label: "Not connected", detail: "" };
  }
  if (health?.token_alerts?.some(a => a.channel === channelId)) {
    return { state: "attention", label: "Needs attention", detail: "Token rejected by Meta" };
  }
  if (channelId === "razorpay") {
    return razorpayStatus(settingValue(settings, RAZORPAY_ACCOUNT_STATUS_KEY));
  }
  // Meta Ads is polled on a schedule, so "no events" would read as broken.
  if (channelId === "meta_ads") {
    const lastSync = settingValue(settings, "meta_ads_last_sync_at");
    return lastSync
      ? { state: "synced", label: "Synced", detail: `Click-to-WhatsApp · ${timeAgo(lastSync)}` }
      : { state: "waiting", label: "Awaiting sync", detail: "Connected · first sync pending" };
  }
  const lastEvent = health?.health?.[channelId]?.last_event;
  if (lastEvent) return { state: "receiving", label: "Receiving", detail: `Last message ${timeAgo(lastEvent)}` };
  return { state: "waiting", label: "Awaiting first", detail: "Connected · nothing received yet" };
}

/** How the WhatsApp number is connected (backend `whatsapp_mode`). Missing — set up by hand,
 * or connected before the key existed — reads as the WhatsApp Business (Cloud API) way. */
export function whatsappMode(settings: Setting[]): "coexistence" | "cloud_api" {
  return settingValue(settings, "whatsapp_mode") === "coexistence" ? "coexistence" : "cloud_api";
}

/** One number, two rows: the row matching how it is connected shows its status, the other says which way it went. */
export function whatsappTileStatus(
  tileId: "whatsapp" | "whatsapp_coexistence",
  settings: Setting[],
  health: WebhookHealth | null,
): TileStatus {
  const status = channelStatus("whatsapp", settings, health);
  if (status.state === "off") return status;
  const coexistence = whatsappMode(settings) === "coexistence";
  if ((tileId === "whatsapp_coexistence") === coexistence) return status;
  return { state: "elsewhere", label: coexistence ? "Using Coexistence" : "Using WhatsApp Business", detail: "" };
}

/** Rows that are connected, for a group's "N connected". */
export function countConnected(statuses: TileStatus[]): number {
  return statuses.filter(s => s.state !== "off" && s.state !== "elsewhere").length;
}

/** The header badge: how Meta is connected, and whether the Page (and with it the rest) came too. */
export function metaConnectionLabel(mode: "coexistence" | "cloud_api", hasPage: boolean): string {
  if (hasPage) return mode === "coexistence" ? "Coexistence · everything" : "Meta Business · everything";
  return mode === "coexistence" ? "WhatsApp Coexistence only" : "WhatsApp Business only";
}

/** Status of IndiaMART / JustDial from the marketplace status endpoint. */
export function marketplaceStatus(st: MarketplaceStatus | null | undefined): TileStatus {
  if (!st?.connected) return { state: "off", label: "Not connected", detail: "" };
  if (st.last_lead_at) {
    return { state: "receiving", label: "Receiving", detail: `Last enquiry ${timeAgo(st.last_lead_at)} · ${st.leads_this_month} this month` };
  }
  return { state: "waiting", label: "Awaiting first", detail: "Connected · no enquiries yet" };
}

/** The account a row is bound to: an id (number, handle, page, ad account) and a label beside it. */
export function assetFor(id: TileId, settings: Setting[]): { id: string | null; label: string | null } {
  const v = (key: string) => settingValue(settings, key);
  switch (id) {
    case "whatsapp":
    case "whatsapp_coexistence":
      return { id: v("meta_phone_display") ?? v("meta_phone_number_id"), label: v("meta_verified_name") };
    case "instagram": {
      const handle = v("instagram_username");
      const who = handle ? `@${handle}` : v("instagram_page_id");
      return { id: who, label: who ? "via linked Page" : null };
    }
    case "facebook":
      return { id: v("facebook_page_name") ?? v("facebook_page_id"), label: null };
    case "meta_ads":
      return { id: v("meta_ads_account_id"), label: v("meta_ads_account_name") };
    case "razorpay":
      return { id: razorpayOAuthAccount(settings) ?? v("razorpay_key_id"), label: null };
    default:
      return { id: null, label: null };
  }
}

/** " · via your own API keys" for a Meta channel connected by hand; the hub header covers Meta Business. */
export function connectionNote(id: TileId, state: ChannelState, settings: Setting[]): string {
  if (state === "off" || !["whatsapp", "instagram", "facebook", "meta_ads"].includes(id)) return "";
  return resolveConnectionSource(id, settings) === "manual" ? " · via your own API keys" : "";
}
