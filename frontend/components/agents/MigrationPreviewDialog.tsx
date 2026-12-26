"use client";
import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, Info, Loader2, RefreshCw } from "lucide-react";
import {
  MIGRATION_TARGET_OPTIONS,
  agentConfigApi,
  type EngineId,
  type MigrationPreviewReport,
  type MigrationStatusReport,
  type NewAgentEngineId,
} from "@/lib/agentConfigApi";
import { KbDialog } from "@/components/agents/KbDialog";
import { BTN_PRIMARY, BTN_SECONDARY } from "@/components/agents/ui";
import { SegmentedControl } from "@/components/ui/SegmentedControl";

interface MigrationPreviewDialogProps {
  open: boolean;
  agentId: string;
  agentName: string;
  sourceEngine: EngineId;
  onClose: () => void;
  /** Optional explicit acknowledgement callback. Does NOT trigger an automatic engine switch. */
  onAcknowledged?: (report: MigrationPreviewReport) => void;
  /** Optional preloaded report for offline inspection or unit tests. */
  initialReport?: MigrationPreviewReport | null;
}

/**
 * Dry-run migration preview for legacy pinned agents.
 * Strictly read-only: never modifies the agent or switches engines automatically.
 */
export function MigrationPreviewDialog({
  open,
  agentId,
  agentName,
  sourceEngine,
  onClose,
  onAcknowledged,
  initialReport = null,
}: MigrationPreviewDialogProps) {
  const [targetEngine, setTargetEngine] = useState<NewAgentEngineId>("mem0_oss");
  const [report, setReport] = useState<MigrationPreviewReport | null>(initialReport);
  const [durableStatus, setDurableStatus] = useState<MigrationStatusReport | null>(null);
  const [statusLoading, setStatusLoading] = useState(false);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmed, setConfirmed] = useState(false);

  const loadStatus = useCallback(async () => {
    setStatusLoading(true);
    setStatusError(null);
    try {
      const latest = await agentConfigApi.getMigrationReport(agentId);
      setDurableStatus(latest);
    } catch (e) {
      setDurableStatus(null);
      setStatusError(
        e instanceof Error && e.message
          ? e.message
          : "Could not load migration status report from the server.",
      );
    } finally {
      setStatusLoading(false);
    }
  }, [agentId]);

  useEffect(() => {
    if (open) {
      setConfirmed(false);
      setError(null);
      setReport(initialReport ?? null);
      if (!initialReport) {
        loadStatus();
      }
    }
  }, [open, initialReport, loadStatus]);

  const runPreview = async () => {
    setLoading(true);
    setError(null);
    setConfirmed(false);
    try {
      const next = await agentConfigApi.previewMigration(agentId, targetEngine);
      setReport(next);
    } catch (e) {
      setError(
        e instanceof Error && e.message
          ? e.message
          : "Migration preview is not available on this server yet. Your legacy agent remains pinned and unchanged.",
      );
    } finally {
      setLoading(false);
    }
  };

  const hasBlockingConflict = report?.conflicts.some((c) => c.severity === "blocking") ?? false;

  return (
    <KbDialog
      open={open}
      title={`Preview migration · ${agentName}`}
      onClose={onClose}
      footer={
        <>
          <button type="button" onClick={onClose} className={BTN_SECONDARY}>
            Close
          </button>
          <button
            type="button"
            onClick={runPreview}
            disabled={loading}
            className={BTN_SECONDARY}
          >
            {loading ? (
              <>
                <Loader2 size={14} className="animate-spin" aria-hidden="true" />
                Running dry run…
              </>
            ) : report ? (
              "Re-run dry run"
            ) : (
              "Run dry run"
            )}
          </button>
          {report && (
            <button
              type="button"
              onClick={() => onAcknowledged?.(report)}
              disabled={!confirmed || hasBlockingConflict || !report.can_proceed}
              className={BTN_PRIMARY}
            >
              Confirm preview read
            </button>
          )}
        </>
      }
    >
      <div className="space-y-4">
        <div className="flex items-start gap-2.5 rounded-xl border border-primary/20 bg-primary-50/60 p-3 text-xs text-ink">
          <Info size={15} className="mt-0.5 shrink-0 text-primary" aria-hidden="true" />
          <p>
            <strong>Dry run only.</strong> {agentName} is currently pinned to legacy engine{" "}
            <span className="font-mono font-semibold">{sourceEngine}</span>. Previewing migration never edits
            saved memories or switches the engine automatically.
          </p>
        </div>

        {/* Durable migration report / status from GET /config/migration/report */}
        <div className="rounded-xl border border-border-subtle bg-surface-mid/40 p-3 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-ink">Current migration status</span>
            {!initialReport && (
              <button
                type="button"
                onClick={loadStatus}
                disabled={statusLoading}
                className="inline-flex items-center gap-1 text-[11px] font-medium text-primary hover:underline disabled:opacity-50"
              >
                <RefreshCw size={12} className={statusLoading ? "animate-spin" : ""} aria-hidden="true" />
                Refresh
              </button>
            )}
          </div>
          {statusLoading ? (
            <p className="mt-1.5 text-ink-muted">Checking durable migration report…</p>
          ) : statusError ? (
            <p role="alert" className="mt-1.5 text-danger">
              {statusError}
            </p>
          ) : durableStatus && durableStatus.status !== "none" ? (
            <div className="mt-2 space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="rounded-full bg-surface-mid px-2 py-0.5 font-mono text-[11px] font-semibold text-ink">
                  {durableStatus.status}
                </span>
                {durableStatus.target_engine && (
                  <span className="text-ink-secondary">
                    Target: <span className="font-mono">{durableStatus.target_engine}</span>
                  </span>
                )}
                {durableStatus.retrieval_verified !== undefined && (
                  <span className={durableStatus.retrieval_verified ? "text-success" : "text-amber-700"}>
                    {durableStatus.retrieval_verified ? "Retrieval verified" : "Retrieval not yet verified"}
                  </span>
                )}
              </div>
              {(durableStatus.eligible_count !== undefined || durableStatus.excluded_count !== undefined) && (
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                  <StatTile label="Eligible" value={durableStatus.eligible_count ?? 0} tone="ok" />
                  <StatTile label="Excluded" value={durableStatus.excluded_count ?? 0} tone="neutral" />
                  <StatTile
                    label="Conflicts"
                    value={durableStatus.conflict_count ?? 0}
                    tone={(durableStatus.conflict_count ?? 0) > 0 ? "warn" : "ok"}
                  />
                  <StatTile label="Est. paid ops" value={durableStatus.expected_paid_ops ?? 0} tone="neutral" />
                </div>
              )}
              {durableStatus.rollback_until && (
                <p className="text-[11px] text-ink-muted">
                  Rollback window ends: <span className="font-mono">{durableStatus.rollback_until}</span>
                </p>
              )}
            </div>
          ) : (
            <p className="mt-1 text-ink-muted">
              No previous migration report recorded for this agent yet.
            </p>
          )}
        </div>

        <div className="space-y-1.5">
          <span id="migration-target-engine-label" className="block text-sm font-medium text-ink">
            Target engine
          </span>
          <SegmentedControl
            id="migration-target-engine"
            aria-labelledby="migration-target-engine-label"
            value={targetEngine}
            onChange={(val) => {
              setTargetEngine(val);
              setConfirmed(false);
            }}
            options={MIGRATION_TARGET_OPTIONS}
          />
        </div>

        {error && (
          <div role="alert" className="rounded-xl border border-danger/20 bg-danger/5 px-3 py-2.5 text-xs text-danger">
            {error}
          </div>
        )}

        {report && (
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
              <StatTile label="Eligible" value={report.eligible_count} tone="ok" />
              <StatTile label="Excluded" value={report.excluded_count} tone="neutral" />
              <StatTile
                label="Conflicts"
                value={report.conflict_count}
                tone={report.conflict_count > 0 ? "warn" : "ok"}
              />
              <StatTile label="Est. paid ops" value={report.expected_paid_ops} tone="neutral" />
            </div>

            {report.expected_paid_ops_note && (
              <p className="text-xs text-ink-secondary">{report.expected_paid_ops_note}</p>
            )}

            {report.expected_paid_operations && Object.keys(report.expected_paid_operations).length > 0 && (
              <div className="rounded-xl border border-border-subtle bg-surface-mid/40 px-3 py-2 text-[11px] text-ink-secondary">
                <span className="font-semibold text-ink">Estimated operations breakdown:</span>{" "}
                {Object.entries(report.expected_paid_operations)
                  .map(([k, v]) => `${k.replace(/_/g, " ")}: ${v}`)
                  .join(" · ")}
              </div>
            )}

            {report.blocked && report.block_reasons && report.block_reasons.length > 0 && (
              <div role="alert" className="rounded-xl border border-danger/30 bg-danger/5 px-3 py-2 text-xs text-danger">
                <p className="font-semibold">Migration preview blocked:</p>
                <ul className="mt-1 list-disc pl-5">
                  {report.block_reasons.map((r) => (
                    <li key={r}>{r}</li>
                  ))}
                </ul>
              </div>
            )}

            {report.conflicts.length > 0 && (
              <div className="space-y-1.5">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-secondary">
                  Conflicts to review ({report.conflicts.length})
                </h3>
                <ul className="space-y-1.5">
                  {report.conflicts.map((c) => (
                    <li
                      key={`${c.code}-${c.summary}`}
                      className={`flex items-start gap-2 rounded-xl border px-3 py-2 text-xs ${
                        c.severity === "blocking"
                          ? "border-danger/30 bg-danger/5 text-danger"
                          : "border-amber-200 bg-amber-50 text-amber-900"
                      }`}
                    >
                      <AlertTriangle size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
                      <span>
                        <span className="font-mono font-semibold">{c.code}</span>
                        {c.count !== undefined ? ` (${c.count})` : ""} — {c.summary}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            <div className="space-y-1.5">
              <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-secondary">
                Irrecoverable differences
              </h3>
              {report.irrecoverable_differences.length === 0 ? (
                <p className="flex items-center gap-1.5 text-xs text-success">
                  <CheckCircle2 size={14} aria-hidden="true" />
                  No irrecoverable differences reported for this preview.
                </p>
              ) : (
                <ul className="list-disc space-y-1 pl-5 text-xs text-ink-secondary">
                  {report.irrecoverable_differences.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              )}
            </div>

            <label className="flex cursor-pointer items-start gap-2.5 rounded-xl border border-border p-3 text-xs text-ink">
              <input
                type="checkbox"
                checked={confirmed}
                onChange={(e) => setConfirmed(e.target.checked)}
                disabled={hasBlockingConflict || !report.can_proceed}
                className="mt-0.5 h-3.5 w-3.5 accent-primary"
              />
              <span>
                I have reviewed the eligible counts, conflicts, estimated API operations, and irrecoverable
                differences. Confirming only records preview acknowledgement — it never auto-deletes source
                memories or switches the engine without verification.
              </span>
            </label>

            {hasBlockingConflict && (
              <p role="alert" className="text-xs font-medium text-danger">
                One or more blocking conflicts must be resolved before migration can be confirmed.
              </p>
            )}
          </div>
        )}
      </div>
    </KbDialog>
  );
}

function StatTile({
  label,
  value,
  tone,
}: {
  label: string;
  value: number;
  tone: "ok" | "warn" | "neutral";
}) {
  const color =
    tone === "ok" ? "text-success" : tone === "warn" ? "text-amber-700" : "text-ink";
  return (
    <div className="rounded-xl border border-border-subtle bg-surface-mid/60 px-3 py-2">
      <p className="text-[11px] font-medium text-ink-muted">{label}</p>
      <p className={`mt-0.5 text-lg font-bold tabular-nums ${color}`}>{value.toLocaleString()}</p>
    </div>
  );
}
