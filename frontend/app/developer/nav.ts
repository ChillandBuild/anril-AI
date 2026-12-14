// The Developer console's pages. `soon` is what the empty page says until that part is built. A built page has
// no `soon` and its own folder under (console)/, which takes over from the shared [section] page.

export type DeveloperSlug = "bugs" | "agents" | "agent-rules" | "schedulers" | "health" | "logs";

export const DEVELOPER_NAV: { slug: DeveloperSlug; label: string; soon?: string }[] = [
  { slug: "bugs", label: "Bugs and fixes", soon: "Every reported or detected problem in one list, with its status and fix." },
  { slug: "agents", label: "Agent activity", soon: "Each agent run: what it looked at, how it ended and what it cost." },
  { slug: "agent-rules", label: "Agent rules and cost", soon: "What agents may change, and the monthly spending limit." },
  { slug: "schedulers", label: "Schedulers" },
  { slug: "health", label: "Backend health", soon: "Deploys, server errors and the latest test result." },
  { slug: "logs", label: "Logs and webhooks" },
];

export const DEVELOPER_HOME = `/developer/${DEVELOPER_NAV[0].slug}`;

export function developerPage(slug: string) {
  return DEVELOPER_NAV.find((p) => p.slug === slug) ?? null;
}
