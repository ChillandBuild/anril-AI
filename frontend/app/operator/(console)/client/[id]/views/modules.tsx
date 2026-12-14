"use client";
import { useEffect, useState } from "react";
import { operatorFetch, relTime } from "@/lib/operator";
import { SkeletonTable } from "../components/skeleton";
import type { SectionType } from "../sidebar";
import { startActing } from "@/lib/acting";
import { clearRoleCache } from "@/app/dashboard/contexts/AuthRoleContext";

type ModuleState = "off" | "active" | "idle" | "unused" | "unchecked";

interface ModuleStatus {
  key: string;
  label: string;
  priority: "high" | "medium" | "low";
  state: ModuleState;
  last_activity: string | null;
  problem: string | null;
}

const STATE_LABEL: Record<ModuleState, { text: string; cls: string }> = {
  active: { text: "Active", cls: "bg-success/10 text-success" },
  idle: { text: "Idle (30+ days)", cls: "bg-warning/10 text-warning" },
  unused: { text: "Never used", cls: "bg-surface-muted text-ink-secondary" },
  off: { text: "Off for this client", cls: "bg-surface-muted text-ink-muted" },
  unchecked: { text: "No status check yet", cls: "bg-surface-muted text-ink-muted" },
};

const PRIORITY_ORDER = { high: 0, medium: 1, low: 2 } as const;

// Existing admin screens that show more about a module. Display only: modules.ts guards the list itself.
const OPEN_SECTION: Partial<Record<string, SectionType>> = {
  conversations: "conversations",
  customers: "segments",
  "inbound-leads": "inbound",
  reach: "outbound",
  templates: "templates",
  numbers: "numbers",
  knowledge: "knowledge",
  team: "team",
  reports: "analytics",
  brain: "brain",
  settings: "config",
  calling: "tc-dialer",
  sms: "config",
};

export function ModulesView({ tenantId, onOpenSection }: { tenantId: string; onOpenSection?: (s: SectionType) => void }) {
  const [rows, setRows] = useState<ModuleStatus[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    operatorFetch<{ modules: ModuleStatus[] }>(`/api/v1/operator/clients/${tenantId}/modules`)
      .then((data) => { if (!cancelled) setRows(data.modules); })
      .catch((e) => { if (!cancelled) setError(e instanceof Error ? e.message : "Failed to load"); });
    return () => { cancelled = true; };
  }, [tenantId]);

  if (error) return <p className="text-sm text-danger">{error}</p>;
  if (!rows) return <SkeletonTable rows={8} />;

  const sorted = [...rows].sort(
    (a, b) => Number(Boolean(b.problem)) - Number(Boolean(a.problem)) || PRIORITY_ORDER[a.priority] - PRIORITY_ORDER[b.priority],
  );

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-4">
        <div>
        <h2 className="text-lg font-bold text-ink">Modules</h2>
        <p className="text-sm text-ink-muted mt-1">
          Every part of this client&apos;s dashboard, with whether it is on and when it last did anything. Modules with a problem come first.
        </p>
        </div>
        <button
          type="button"
          onClick={() => { clearRoleCache(); startActing(tenantId); window.location.href = "/dashboard"; }}
          className="shrink-0 rounded-lg bg-primary px-3 py-2 text-xs font-bold text-white"
          title="Open this client's own dashboard as its owner. Every change you save is written to the audit log."
        >
          Act for this client
        </button>
      </div>
      <div className="rounded-xl border border-[#e2e8f0] bg-background overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-xs text-ink-muted">
              <th className="px-4 py-2 font-semibold">Module</th>
              <th className="px-4 py-2 font-semibold">Status</th>
              <th className="px-4 py-2 font-semibold">Last activity</th>
              <th className="px-4 py-2 font-semibold">Problem</th>
              <th className="px-4 py-2" />
            </tr>
          </thead>
          <tbody>
            {sorted.map((m) => {
              const state = STATE_LABEL[m.state];
              const target = OPEN_SECTION[m.key];
              return (
                <tr key={m.key} className="border-t border-[#eef0f5]">
                  <td className="px-4 py-2.5 font-semibold text-ink">{m.label}</td>
                  <td className="px-4 py-2.5">
                    <span className={`inline-block rounded-full px-2.5 py-0.5 text-xs font-semibold ${state.cls}`}>{state.text}</span>
                  </td>
                  <td className="px-4 py-2.5 text-ink-secondary">{m.last_activity ? relTime(m.last_activity) : "—"}</td>
                  <td className={`px-4 py-2.5 ${m.problem ? "text-danger font-medium" : "text-ink-muted"}`}>{m.problem ?? "None"}</td>
                  <td className="px-4 py-2.5 text-right">
                    {target && onOpenSection && (
                      <button onClick={() => onOpenSection(target)} className="text-xs font-semibold text-primary hover:underline">
                        Open
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
