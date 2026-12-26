// Memory Lab's pages, in menu order.
export const LAB_SECTIONS = [
  { slug: "", label: "Overview" },
  { slug: "inspector", label: "Memory Inspector" },
  { slug: "replay", label: "Conversation Replay" },
  { slug: "traces", label: "Pipeline Traces" },
  { slug: "evaluations", label: "Evaluations" },
  { slug: "engines", label: "Engine Comparison" },
  { slug: "models", label: "Model Comparison" },
  { slug: "cost", label: "Cost & Performance" },
  { slug: "config", label: "Configuration" },
  { slug: "health", label: "Health & Alerts" },
] as const;

export type LabSlug = (typeof LAB_SECTIONS)[number]["slug"];
export const LAB_HOME = "/developer/memory-lab";

/** Every link carries its tenant, so a page can never open on somebody else's records by accident. */
export function labHref(slug: LabSlug, params: Record<string, string | null | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v) q.set(k, v);
  const s = q.toString();
  return `${LAB_HOME}${slug ? `/${slug}` : ""}${s ? `?${s}` : ""}`;
}
