// The Developer console's pages. `soon` is what the empty page says until that part is built; a page gets
// its own folder under (console)/ then, which takes over from the shared [section] page.

export const DEVELOPER_NAV = [
  { slug: "bugs", label: "Bugs and fixes", soon: "Every reported or detected problem in one list, with its status and fix." },
  { slug: "agents", label: "Agent activity", soon: "Each agent run: what it looked at, how it ended and what it cost." },
  { slug: "agent-rules", label: "Agent rules and cost", soon: "What agents may change, and the monthly spending limit." },
  { slug: "schedulers", label: "Schedulers", soon: "Scheduled jobs and their last runs. For now they are in the Admin console." },
  { slug: "health", label: "Backend health", soon: "Deploys, server errors and the latest test result." },
  { slug: "logs", label: "Logs and webhooks", soon: "Recent webhook failures, read only." },
] as const;

export const DEVELOPER_HOME = `/developer/${DEVELOPER_NAV[0].slug}`;

export function developerPage(slug: string) {
  return DEVELOPER_NAV.find((p) => p.slug === slug) ?? null;
}
