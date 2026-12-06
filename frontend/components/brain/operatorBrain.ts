// Types and pure helpers for the operator console's Aira Brain tab and the clients-list
// "Waiting approvals" column. Mirrors backend/app/services/operator_brain*.py.
import type { BrainResponse } from "./types";

export type OperatorRowState = "ok" | "missing" | "off" | "attention";

export interface OperatorRow {
  key: string;
  label: string;
  state: OperatorRowState;
  detail: string;
  /** The existing page that edits it. */
  href: string;
  /** "config" when that page is the client console's Config view (switched in place). */
  section: string | null;
}

export interface HistoryEntry {
  id: string;
  at: string;
  label: string;
  target: string | null;
  kind: "description" | "facts";
  by_user_id: string | null;
}

export interface OperatorHistory {
  entries: HistoryEntry[];
  dismissed_conflicts: number;
}

export interface FallbackSignals {
  count: number;
  window_days: number;
  escalation_enabled: boolean;
  triggers: Record<string, boolean>;
  /** "Counts only when inbox escalation is on" (or the partial-coverage variant); null when fully on. */
  note: string | null;
}

export interface OperatorBrainResponse extends BrainResponse {
  tenant: { id: string; name: string | null };
  operator_rows: OperatorRow[];
  history: OperatorHistory;
  fallback_signals: FallbackSignals;
}

export interface FleetWaitingRow {
  tenant_id: string;
  waiting_count: number;
}

export interface FleetWaitingResponse {
  data: FleetWaitingRow[];
}

/** tenant_id -> row. A tenant missing from the map has nothing waiting. */
export function fleetWaitingByTenant(rows: readonly FleetWaitingRow[]): Map<string, FleetWaitingRow> {
  return new Map(rows.map((row) => [row.tenant_id, row]));
}

/** Text for the clients-list column: "None" or the number of things waiting. */
export function waitingColumnText(row: FleetWaitingRow | undefined): string {
  if (!row || row.waiting_count === 0) return "None";
  return String(row.waiting_count);
}

export function isOperatorBrainResponse(body: unknown): body is OperatorBrainResponse {
  if (typeof body !== "object" || body === null) return false;
  const b = body as Record<string, unknown>;
  return (
    typeof b.headline === "object" && b.headline !== null &&
    typeof b.waiting === "object" && b.waiting !== null &&
    Array.isArray(b.inputs) &&
    Array.isArray(b.handovers) &&
    typeof b.status === "object" && b.status !== null &&
    Array.isArray(b.operator_rows) &&
    typeof b.history === "object" && b.history !== null &&
    typeof b.fallback_signals === "object" && b.fallback_signals !== null
  );
}
