import {
  BellRing,
  Bot,
  Building2,
  Clock,
  CreditCard,
  Headset,
  Megaphone,
  MessageCircle,
  RadioTower,
  Receipt,
  Repeat,
  ShieldCheck,
  Sparkles,
  Store,
  Target,
  Type,
  UserCircle,
  Wallet,
  type LucideIcon,
} from "lucide-react";
import type { NavAccess } from "@/components/nav/navSections";

/** The four groups of the Settings list and the Settings home cards, in display order. */
export type SettingsGroup = "My business" | "Connections" | "Team & roles" | "Alerts & automations";

export type SettingsNavItem = {
  href: string;
  icon: LucideIcon;
  label: string;
  /** null = the one link under the groups (Plans & subscription): no heading, no card. */
  group: SettingsGroup | null;
  entitlement?: "notifications" | "claude" | "owner_whatsapp";
  /** Any of these permissions opens the page (owners always pass). */
  permissionAny: readonly string[];
  /** Open to everyone logged in, whatever their permissions (Text size). The subscription rule still applies. */
  openToAll?: true;
  /** The page needs an active subscription. False only for Plans & subscription, so unsubscribed users can still pay. */
  needsSubscription: boolean;
};

/** The tenant feature key the operator adds to switch on Anril AI (the Claude connector). */
export const CLAUDE_FEATURE = "claude";
export const CLAUDE_SETTINGS_HREF = "/dashboard/settings/claude";
/** The tenant feature key that switches on Anril in WhatsApp (the team's own phones, on the business's number). */
export const OWNER_WHATSAPP_FEATURE = "owner_whatsapp";
/** Settings › Roles: "Use Anril in WhatsApp". The owner always has it. */
export const OWNER_WHATSAPP_PERMISSION = "owner_whatsapp.use";
export const OWNER_WHATSAPP_HREF = "/dashboard/settings/owner-whatsapp";

export const SETTINGS_HOME_HREF = "/dashboard/settings";
export const ROLES_HREF = "/dashboard/roles";
export const SUBSCRIPTION_HREF = "/dashboard/subscription";

/** The gate every page that used to be a Settings page keeps. */
const SETTINGS_PERMS = ["settings.view", "settings.manage"] as const;
const ROLES_PERMS = ["roles.view", "roles.manage"] as const;
const SUBSCRIPTION_PERMS = ["subscription.view", "subscription.manage"] as const;

const settingsPage = (
  href: string, icon: LucideIcon, label: string, group: SettingsGroup, entitlement?: SettingsNavItem["entitlement"],
  permissionAny: readonly string[] = SETTINGS_PERMS,
): SettingsNavItem => ({ href, icon, label, group, entitlement, permissionAny, needsSubscription: true });

// Order here is the order groups and items render in the sidebar, the Settings
// home page and the mobile "More" menu: see sidebar.tsx / MoreMenu.tsx.
export const SETTINGS_ITEMS: SettingsNavItem[] = [
  // Every signed-in person manages their own password and passkeys, so this row has no permission gate.
  { href: "/dashboard/settings/your-account", icon: UserCircle, label: "Your account", group: "My business", permissionAny: [], openToAll: true, needsSubscription: true },
  settingsPage("/dashboard/settings/account", Building2, "Business details & bills", "My business"),
  settingsPage("/dashboard/settings/business-hours", Clock, "Open hours", "My business"),
  settingsPage("/dashboard/settings/businesses", Store, "Businesses on this number", "My business"),
  settingsPage("/dashboard/settings/payments", Wallet, "Payments & advance", "My business"),
  settingsPage("/dashboard/settings/target", Target, "Target & profit", "My business"),
  // Every person picks their own text size, telecallers included, so this row has no permission gate.
  { href: "/dashboard/settings/display", icon: Type, label: "Text size", group: "My business", permissionAny: [], openToAll: true, needsSubscription: true },
  settingsPage("/dashboard/settings/connect-channels", RadioTower, "Channels", "Connections"),
  settingsPage("/dashboard/settings/telecalling-behavior", Headset, "Calling", "Connections"),
  settingsPage("/dashboard/settings/calling-rules", Clock, "Calling rules", "Connections"),
  settingsPage("/dashboard/settings/meta-charges", Receipt, "Limits & Meta charges", "Connections"),
  settingsPage(CLAUDE_SETTINGS_HREF, Sparkles, "Anril AI for Claude", "Connections", "claude"),
  // Its own permission, not settings.view: a team member whose role has "Use Anril in WhatsApp" connects their own phone.
  settingsPage(OWNER_WHATSAPP_HREF, MessageCircle, "Anril in WhatsApp", "Connections", "owner_whatsapp", [OWNER_WHATSAPP_PERMISSION]),
  { href: ROLES_HREF, icon: ShieldCheck, label: "Team & roles", group: "Team & roles", permissionAny: ROLES_PERMS, needsSubscription: true },
  settingsPage("/dashboard/settings/alerts", Megaphone, "Alerts", "Alerts & automations", "notifications"),
  settingsPage("/dashboard/settings/notifications", BellRing, "Push & lead claims", "Alerts & automations", "notifications"),
  { href: "/dashboard/automations", icon: Repeat, label: "Automations", group: "Alerts & automations", permissionAny: ["settings.view", "settings.manage", "templates.view", "templates.manage"], needsSubscription: true },
  { href: SUBSCRIPTION_HREF, icon: CreditCard, label: "Plans & subscription", group: null, permissionAny: SUBSCRIPTION_PERMS, needsSubscription: false },
];

/**
 * Rows the Settings home cards also show, without being Settings pages: they live elsewhere in the
 * sidebar (Replies & handover sits under Anril Setup), so the sidebar's Settings mode and the
 * phone menu leave them out. Inserted before Automations.
 */
export const SETTINGS_HOME_EXTRAS: SettingsNavItem[] = [
  { href: "/dashboard/settings/auto-reply", icon: Bot, label: "Auto-reply & handover", group: "Alerts & automations", permissionAny: SETTINGS_PERMS, needsSubscription: true },
];

/** Groups, in display order, for rendering group headings above their items. */
export const SETTINGS_GROUP_ORDER: SettingsGroup[] = ["My business", "Connections", "Team & roles", "Alerts & automations"];

/** One plain line per group, shown on its Settings home card. */
export const SETTINGS_GROUP_INFO: Record<SettingsGroup, { description: string }> = {
  "My business": { description: "Business details, open hours, businesses on this number, payments, your target and text size." },
  Connections: { description: "Connect your messaging channels and set how calling works." },
  "Team & roles": { description: "Add your team and choose what each person can see." },
  "Alerts & automations": { description: "Choose which alerts reach you and when, how the AI replies, and see every automatic message." },
};

const matchesPath = (pathname: string, href: string) => pathname === href || pathname.startsWith(`${href}/`);

/**
 * Settings mode of the sidebar, and the Settings row's highlight: the Settings
 * home, every settings page, Team & roles and Plans & subscription. Auto-reply,
 * Follow-ups and Inbox & handover stay under /dashboard/settings/ in the address
 * bar but live elsewhere in the menu, so this matches the list's own addresses,
 * not that prefix.
 */
export function isSettingsPath(pathname: string): boolean {
  return pathname === SETTINGS_HOME_HREF || SETTINGS_ITEMS.some((item) => matchesPath(pathname, item.href));
}

export function hasNotificationSettings(purchasedFeatures: string[]): boolean {
  return purchasedFeatures.length === 0
    || purchasedFeatures.includes("inbound_messaging")
    || purchasedFeatures.includes("outbound_messaging");
}

/** Anril AI for Claude is owner-only, and only for a client the operator has switched on. */
export function claudeSettingsOn(role: string | null, enabledFeatures: string[]): boolean {
  return role === "owner" && enabledFeatures.includes(CLAUDE_FEATURE);
}

/** Anril in WhatsApp: only for a client the operator has switched on. Who may open it is the row's own permission. */
export function ownerWhatsappSettingsOn(enabledFeatures: string[]): boolean {
  return enabledFeatures.includes(OWNER_WHATSAPP_FEATURE);
}

/** Entitlement filter only (what the tenant bought / was switched on). Per-user gates are settingsItemsFor / settingsItemsForMember. */
export function getVisibleSettingsItems(purchasedFeatures: string[], claudeOn = false, ownerWhatsappOn = false): SettingsNavItem[] {
  const showNotifications = hasNotificationSettings(purchasedFeatures);

  return SETTINGS_ITEMS.filter((item) => {
    if (item.entitlement === "notifications") return showNotifications;
    if (item.entitlement === "claude") return claudeOn;
    if (item.entitlement === "owner_whatsapp") return ownerWhatsappOn;
    return true;
  });
}

/** May this user open the page? Gate only (no entitlements): the desktop rule, subscription included. */
export function settingsItemVisible(item: SettingsNavItem, access: NavAccess): boolean {
  return (!item.needsSubscription || access.isSubscribed) && (item.openToAll === true || access.canAny([...item.permissionAny]));
}

/** Desktop: the items this user sees, in list order. */
export function settingsItemsFor(access: NavAccess, purchasedFeatures: string[], claudeOn: boolean, ownerWhatsappOn = false): SettingsNavItem[] {
  return getVisibleSettingsItems(purchasedFeatures, claudeOn, ownerWhatsappOn).filter((item) => settingsItemVisible(item, access));
}

/**
 * Phone drawer: the same gates minus the subscription check, which the drawer has
 * never made (every drawer row is permission-only). A page the user cannot use
 * while unsubscribed is bounced to Home by the dashboard layout, as before.
 */
export function settingsItemsForMember(
  role: string | null, permissions: string[], purchasedFeatures: string[], claudeOn: boolean, ownerWhatsappOn = false,
): SettingsNavItem[] {
  return getVisibleSettingsItems(purchasedFeatures, claudeOn, ownerWhatsappOn).filter(
    (item) => role === "owner" || item.openToAll === true || item.permissionAny.some((permission) => permissions.includes(permission)),
  );
}

/** The Settings home cards: the Settings pages this user may open, plus SETTINGS_HOME_EXTRAS (same gates), extras before Automations. */
export function settingsHomeItemsFor(access: NavAccess, purchasedFeatures: string[], claudeOn: boolean, ownerWhatsappOn = false): SettingsNavItem[] {
  const items = settingsItemsFor(access, purchasedFeatures, claudeOn, ownerWhatsappOn);
  const extras = SETTINGS_HOME_EXTRAS.filter((item) => settingsItemVisible(item, access));
  const at = items.findIndex((item) => item.href === "/dashboard/automations");
  return at < 0 ? [...items, ...extras] : [...items.slice(0, at), ...extras, ...items.slice(at)];
}

/** The grouped shape the sidebar list, the drawer and the home cards all render. */
export function groupSettingsItems(items: readonly SettingsNavItem[]): {
  groups: { group: SettingsGroup; items: SettingsNavItem[] }[];
  /** Items with no group, shown after the groups (Plans & subscription). */
  loose: SettingsNavItem[];
} {
  return {
    groups: SETTINGS_GROUP_ORDER.flatMap((group) => {
      const inGroup = items.filter((item) => item.group === group);
      return inGroup.length > 0 ? [{ group, items: inGroup }] : [];
    }),
    loose: items.filter((item) => item.group === null),
  };
}

/** The row to light up in a list: the item with the longest address that matches the page. */
export function activeSettingsItem(items: readonly SettingsNavItem[], pathname: string): SettingsNavItem | null {
  return items
    .filter((item) => matchesPath(pathname, item.href))
    .reduce<SettingsNavItem | null>((best, item) => (!best || item.href.length > best.href.length ? item : best), null);
}
