import type { CatalogPayload, ClientPolicy } from "@/lib/agentConfigApi";

/** What the business may change on its own agents. */
export const POLICY_PERMISSIONS = [
  ["allow_advanced_timing", "Extraction timing edits", "Allow batch and hybrid_batch timing controls."],
  ["allow_specialised_writers", "Specialised writers (Ninai)", "Allow semantic, episodic, and procedural writer splits."],
  ["allow_small_talk", "Small-talk routing", "Allow routing casual greetings to a lighter model."],
  ["allow_fallbacks", "Fallback chains", "Allow independent ordered reply & writer fallback lists."],
  ["allow_retention_edit", "Retention day edits", "Allow setting per-agent memory & chat retention windows."],
] as const satisfies readonly (readonly [keyof ClientPolicy, string, string])[];

/** A business can't create an agent without one of each of these, so an empty list says so. */
export function emptyAllowedNote(list: readonly string[], what: string): string | null {
  return list.length ? null : `No ${what} is ticked, so this client can't create agents yet.`;
}

type Role = "reply" | "writer";

/** Every catalogue model with its two "allow" boxes. A blocked model can be removed, never added. */
export function PolicyModelsTable({
  models,
  allowedReply,
  allowedWriter,
  onToggle,
}: {
  models: CatalogPayload["models"];
  allowedReply: string[];
  allowedWriter: string[];
  onToggle: (role: Role, modelId: string) => void;
}) {
  return (
    <div className="overflow-x-auto rounded-xl border border-border-subtle">
      <table className="w-full min-w-[560px] text-left text-xs">
        <thead className="bg-surface-mid/70 text-[11px] font-semibold uppercase tracking-wide text-ink-muted">
          <tr>
            <th className="px-3 py-2.5">Model</th>
            <th className="px-3 py-2.5">Provider / Route</th>
            <th className="px-3 py-2.5 text-center">Reply</th>
            <th className="px-3 py-2.5 text-center">Writer</th>
            <th className="px-3 py-2.5">Notes / Availability</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-subtle">
          {models.map((m) => {
            const blocked = m.verification_status === "blocked";
            const box = (role: Role, allowed: boolean) => (
              <input
                type="checkbox"
                aria-label={`Allow ${m.display_name} as ${role} model`}
                checked={allowed}
                disabled={blocked && !allowed}
                onChange={() => onToggle(role, m.model_id)}
                className="h-4 w-4 accent-primary disabled:opacity-40"
              />
            );
            return (
              <tr key={m.model_id} className="hover:bg-surface-mid/30">
                <td className="px-3 py-2.5">
                  <p className="font-semibold text-ink">{m.display_name}</p>
                  <p className="font-mono text-[11px] text-ink-muted">{m.model_id}</p>
                  {blocked && (
                    <span className="mt-0.5 inline-block rounded bg-danger/10 px-1.5 py-0.5 text-[10px] font-medium text-danger">
                      Blocked
                    </span>
                  )}
                  {m.service_tier === "default" && (
                    <span className="mt-0.5 inline-block rounded bg-blue-50 px-1.5 py-0.5 text-[10px] font-medium text-blue-700">
                      standard tier (never Flex)
                    </span>
                  )}
                </td>
                <td className="px-3 py-2.5">
                  <p className="capitalize text-ink">{m.provider}</p>
                  <p className="font-mono text-[11px] text-ink-muted">{m.default_route}</p>
                </td>
                <td className="px-3 py-2.5 text-center">
                  {m.can_reply ? box("reply", allowedReply.includes(m.model_id)) : <span className="text-ink-muted">—</span>}
                </td>
                <td className="px-3 py-2.5 text-center">
                  {m.can_write ? (
                    box("writer", allowedWriter.includes(m.model_id))
                  ) : (
                    <span className="text-[10px] text-ink-muted">Reply only</span>
                  )}
                </td>
                <td className="max-w-[220px] px-3 py-2.5 text-[11px] text-ink-secondary">{m.notes || "—"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
