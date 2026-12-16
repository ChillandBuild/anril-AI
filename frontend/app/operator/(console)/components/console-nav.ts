// The Admin console's pages: one list for the icon strip, the page header and the home cards.
import { Bot, Cpu, CreditCard, Inbox, KeyRound, ScrollText, ShoppingCart, Sparkles, Users, type LucideIcon } from "lucide-react";
import type { AttentionCounts } from "@/lib/operatorAttention";

export const HOME_HREF = "/operator";
export const CLIENTS_HREF = "/operator/clients";

export interface ConsolePage {
  href: string;
  label: string;
  /** One line under the title in the page header. */
  subtitle: string;
  icon: LucideIcon;
  /** Pages in the same group sit together in the icon strip, with a thin line between groups. */
  group: "work" | "requests" | "billing" | "platform";
  /** The count shown on the page's icon. */
  count?: (c: AttentionCounts) => number;
  urgent?: boolean;
}

export const CONSOLE_PAGES: ConsolePage[] = [
  { href: "/operator/attention", label: "Needs attention", subtitle: "Everything waiting on you, most urgent first. Open an item to act on it.", icon: Inbox, group: "work",
    count: (c) => Object.values(c).reduce((a, b) => a + b, 0), urgent: true },
  { href: CLIENTS_HREF, label: "Clients", subtitle: "Provision and manage tenant accounts.", icon: Users, group: "work" },
  { href: "/operator/subscription-requests", label: "Subscription requests", subtitle: "Cart submissions and top-up asks awaiting review.", icon: ShoppingCart, group: "requests",
    count: (c) => c.subscription_requests },
  { href: "/operator/password-help", label: "Password help", subtitle: "People who tapped “Forgot password”. Call them back, set a new password, then mark it done.", icon: KeyRound, group: "requests",
    count: (c) => c.password_help },
  { href: "/operator/ai-spend", label: "AI Spend", subtitle: "Token use and estimated cost across every client: you fund every provider account.", icon: Cpu, group: "billing" },
  { href: "/operator/subscription", label: "Subscription", subtitle: "Price the catalog clients build their cart from, and author discounted packages.", icon: CreditCard, group: "billing" },
  { href: "/operator/prompt-template", label: "Master Prompt", subtitle: "One prompt shared by every client. Saving here changes every client’s replies, live.", icon: Sparkles, group: "platform" },
  { href: "/operator/audit-log", label: "Audit Log", subtitle: "Track all operator actions across clients.", icon: ScrollText, group: "platform" },
  { href: "/operator/mcp", label: "MCP", subtitle: "Lets AI apps like Claude work with Anril. Your own connector on top, one switch per client below.", icon: Bot, group: "platform" },
];

/** The page a path belongs to. A client's own pages belong to Clients. */
export function consolePageFor(pathname: string | null): ConsolePage | null {
  if (!pathname) return null;
  if (pathname.startsWith("/operator/client/")) return CONSOLE_PAGES.find((p) => p.href === CLIENTS_HREF) ?? null;
  return CONSOLE_PAGES.find((p) => pathname === p.href || pathname.startsWith(`${p.href}/`)) ?? null;
}

/** "9", or "99+"; nothing when there is nothing to count. */
export function countLabel(n: number | undefined): string | null {
  if (!n) return null;
  return n > 99 ? "99+" : String(n);
}

/** The search box in the header and on the home page opens the Ctrl K quick search through this event. */
export const OPEN_PALETTE_EVENT = "operator:open-palette";
