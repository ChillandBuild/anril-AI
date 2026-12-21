"use client";
import { useState } from "react";
import { AlertTriangle, Power, PowerOff } from "lucide-react";
import { toast } from "sonner";
import { operatorFetch } from "@/lib/operator";
import { ConfirmModal } from "@/components/ConfirmModal";
import type { OverviewData } from "../types";

export function SuspendView({ tenantId, overview, onReload, setError }: {
  tenantId: string;
  overview: OverviewData | null;
  onReload: () => void;
  setError: (e: string | null) => void;
}) {
  const [saving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState(false);

  if (!overview) return null;
  const isActive = overview.tenant.status === "active";
  const clientName = overview.tenant.name || "this client";

  async function handleToggleStatus() {
    setSaving(true);
    try {
      const res = await operatorFetch<{ attendance_told?: boolean }>(`/api/v1/operator/clients/${tenantId}/status`, {
        method: "PATCH",
        body: JSON.stringify({ status: isActive ? "suspended" : "active" }),
      });
      onReload();
      if (res?.attendance_told === false) {
        toast.error("Saved, but Staff Attendance did not change with it. Activate and suspend again in a few minutes.");
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to update status");
    } finally {
      setConfirming(false);
      setSaving(false);
    }
  }

  return (
    <div className="max-w-lg">
      <div className={`rounded-card border bg-white p-6 shadow-sm ${isActive ? "border-danger/30" : "border-border"}`}>
        <div className="mb-4 flex items-center gap-3">
          <div className={`flex h-12 w-12 items-center justify-center rounded-full ${isActive ? "bg-danger/10 text-danger" : "bg-success/10 text-success"}`}>
            {isActive ? <AlertTriangle size={24} /> : <Power size={24} />}
          </div>
          <div>
            <h3 className="text-lg font-bold text-ink">{isActive ? "Suspend Client" : "Activate Client"}</h3>
            <p className="text-xs text-ink-muted">{isActive ? "Temporarily disable all services" : "Re-enable all services"}</p>
          </div>
        </div>
        <p className="mb-4 text-sm text-ink-secondary">
          {isActive
            ? "The client loses access until you activate them again. Their data stays."
            : "This client is suspended now."}
        </p>
        <button
          type="button"
          onClick={() => setConfirming(true)}
          disabled={saving}
          className={`flex w-full items-center justify-center gap-2 rounded-xl px-4 py-3 text-sm font-bold text-white transition-colors disabled:opacity-40 ${
            isActive ? "bg-danger hover:bg-danger/90" : "bg-primary hover:bg-primary-dark"
          }`}
        >
          {isActive ? <PowerOff size={16} /> : <Power size={16} />}
          {isActive ? "Suspend Client" : "Activate Client"}
        </button>
      </div>

      <ConfirmModal
        open={confirming}
        onClose={() => setConfirming(false)}
        onConfirm={handleToggleStatus}
        title={isActive ? `Suspend ${clientName}?` : `Activate ${clientName}?`}
        description={
          isActive
            ? `Suspended clients lose access to all services immediately. Are you sure you want to suspend ${clientName}?`
            : `${clientName} will regain access to all services immediately. Are you sure you want to activate this client?`
        }
        confirmLabel={isActive ? "Suspend" : "Activate"}
        tone={isActive ? "danger" : "primary"}
        loading={saving}
      />
    </div>
  );
}
