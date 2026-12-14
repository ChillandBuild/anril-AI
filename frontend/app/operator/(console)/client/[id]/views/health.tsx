"use client";
import { useEffect, useState } from "react";
import { Activity, CheckCircle2, XCircle, AlertTriangle } from "lucide-react";
import { operatorFetch } from "@/lib/operator";
import { SkeletonCard, SkeletonTable } from "../components/skeleton";

interface ChannelData {
  status: "healthy" | "unhealthy" | "no_messages" | "not_configured";
  last_inbound: string | null;
}

interface DeliveryStats {
  sent: number;
  delivered: number;
  failed: number;
  success_rate: number;
}

interface RecentError {
  message_id: string;
  error: string | null;
  created_at: string;
}

interface Incident {
  id: string;
  type: string;
  severity: string;
  message: string;
  created_at: string;
}

interface HealthData {
  channels: Record<string, ChannelData>;
  token_status: "valid" | "expired" | "not_set";
  delivery_7d: DeliveryStats;
  recent_errors: RecentError[];
  open_incidents: Incident[];
}

const CHANNEL_STATUS: Record<ChannelData["status"], { label: string; dot: string; text: string }> = {
  healthy: { label: "Healthy", dot: "bg-success animate-pulse", text: "text-success" },
  unhealthy: { label: "Unhealthy", dot: "bg-danger", text: "text-danger" },
  no_messages: { label: "No messages yet", dot: "bg-ink-muted", text: "text-ink-muted" },
  not_configured: { label: "Not Configured", dot: "bg-ink-muted", text: "text-ink-muted" },
};

function tokenBadge(status: string) {
  switch (status) {
    case "valid":
      return <span className="inline-flex items-center gap-1 text-xs text-success"><CheckCircle2 size={12} /> Valid</span>;
    case "expired":
      return <span className="inline-flex items-center gap-1 text-xs text-danger"><XCircle size={12} /> Expired</span>;
    default:
      return <span className="inline-flex items-center gap-1 text-xs text-ink-muted"><XCircle size={12} /> Not Set</span>;
  }
}

export function HealthView({ tenantId }: { tenantId: string }) {
  const [health, setHealth] = useState<HealthData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    operatorFetch<HealthData>(`/api/v1/operator/clients/${tenantId}/health`)
      .then(setHealth)
      .catch(e => setError(e instanceof Error ? e.message : "Failed to load health"))
      .finally(() => setLoading(false));
  }, [tenantId]);

  if (loading) {
    return (
      <div className="space-y-6">
        <div className="grid grid-cols-4 gap-4">
          {Array.from({ length: 4 }).map((_, i) => <SkeletonCard key={i} />)}
        </div>
        <SkeletonCard />
        <SkeletonTable rows={3} />
      </div>
    );
  }

  if (error) {
    return (
      <div className="p-4 bg-red-50 border border-danger/20 rounded-xl text-sm text-danger">
        {error}
      </div>
    );
  }

  if (!health) return null;

  const ds = health.delivery_7d;
  const successPct = ds.success_rate;
  const channelEntries = Object.entries(health.channels);

  return (
    <div className="space-y-6">
      {/* Channel Health */}
      <div>
        <div className="mb-3 flex items-center justify-between gap-3">
          <h3 className="text-sm font-semibold text-ink flex items-center gap-2">
            <Activity size={16} className="text-ink-muted" />
            Channel Health
          </h3>
          <span className="flex items-center gap-1.5 text-xs text-ink-muted">
            WhatsApp Token: {tokenBadge(health.token_status)}
          </span>
        </div>
        <div className="grid grid-cols-4 gap-4">
          {channelEntries.map(([channel, ch]) => (
            <div key={channel} className="bg-white rounded-card border border-border p-4 shadow-sm">
              <div className="flex items-center gap-2 mb-2">
                <span className={`w-2 h-2 rounded-full ${CHANNEL_STATUS[ch.status].dot}`} />
                <span className="text-sm font-medium text-ink capitalize">{channel}</span>
              </div>
              <span className={`text-xs font-medium ${CHANNEL_STATUS[ch.status].text}`}>
                {CHANNEL_STATUS[ch.status].label}
              </span>
            </div>
          ))}
        </div>
      </div>

      {/* Delivery Stats (7d) */}
      <div className="bg-white rounded-card border border-border p-5 shadow-sm">
        <h3 className="text-sm font-semibold text-ink mb-4">Delivery Stats (7 days)</h3>
        <div className="grid grid-cols-4 gap-4 mb-4">
          <div>
            <p className="text-xs text-ink-muted uppercase tracking-wider">Sent</p>
            <p className="text-lg font-bold text-ink">{ds.sent.toLocaleString()}</p>
          </div>
          <div>
            <p className="text-xs text-ink-muted uppercase tracking-wider">Delivered</p>
            <p className="text-lg font-bold text-success">{ds.delivered.toLocaleString()}</p>
          </div>
          <div>
            <p className="text-xs text-ink-muted uppercase tracking-wider">Failed</p>
            <p className="text-lg font-bold text-danger">{ds.failed.toLocaleString()}</p>
          </div>
          <div>
            <p className="text-xs text-ink-muted uppercase tracking-wider">Success Rate</p>
            <p className="text-lg font-bold text-ink">{successPct.toFixed(1)}%</p>
          </div>
        </div>
        {/* Visual bar */}
        <div className="w-full h-3 bg-surface-mid rounded-full overflow-hidden">
          <div
            className="h-full bg-success rounded-full transition-all duration-500"
            style={{ width: `${Math.min(successPct, 100)}%` }}
          />
        </div>
        <div className="flex justify-between text-xs text-ink-muted mt-1">
          <span>0%</span>
          <span>100%</span>
        </div>
      </div>

      {/* Recent Errors */}
      {health.recent_errors.length > 0 && (
        <div className="bg-white rounded-card border border-border overflow-hidden shadow-sm">
          <div className="px-5 py-3 bg-surface-mid border-b border-border-subtle">
            <h3 className="text-sm font-semibold text-ink flex items-center gap-2">
              <AlertTriangle size={14} className="text-warning" />
              Recent Delivery Errors
            </h3>
          </div>
          <table className="w-full text-sm">
            <thead>
              <tr className="bg-surface-mid text-left">
                <th className="px-5 py-2.5 text-xs font-semibold text-ink-muted uppercase tracking-wider">Error</th>
                <th className="px-5 py-2.5 text-xs font-semibold text-ink-muted uppercase tracking-wider">Time</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle">
              {health.recent_errors.map((err, i) => (
                <tr key={i} className="hover:bg-surface-mid/50 transition-colors">
                  <td className="px-5 py-3 text-ink">{err.error || "Unknown error"}</td>
                  <td className="px-5 py-3 text-ink-muted">{new Date(err.created_at).toLocaleString("en-IN")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Open Incidents */}
      {health.open_incidents.length > 0 && (
        <div className="bg-white rounded-card border border-border overflow-hidden shadow-sm">
          <div className="px-5 py-3 bg-surface-mid border-b border-border-subtle">
            <h3 className="text-sm font-semibold text-ink flex items-center gap-2">
              <XCircle size={14} className="text-danger" />
              Open Incidents
            </h3>
          </div>
          <table className="w-full text-sm">
            <thead>
              <tr className="bg-surface-mid text-left">
                <th className="px-5 py-2.5 text-xs font-semibold text-ink-muted uppercase tracking-wider">Type</th>
                <th className="px-5 py-2.5 text-xs font-semibold text-ink-muted uppercase tracking-wider">Severity</th>
                <th className="px-5 py-2.5 text-xs font-semibold text-ink-muted uppercase tracking-wider">Message</th>
                <th className="px-5 py-2.5 text-xs font-semibold text-ink-muted uppercase tracking-wider">Created</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle">
              {health.open_incidents.map(inc => (
                <tr key={inc.id} className="hover:bg-surface-mid/50 transition-colors">
                  <td className="px-5 py-3 text-ink font-mono text-xs">{inc.type}</td>
                  <td className="px-5 py-3">
                    <span className={`px-2 py-0.5 rounded-full text-xs font-medium ${
                      inc.severity === "critical" ? "bg-danger/10 text-danger" :
                      inc.severity === "warning" ? "bg-warning/10 text-warning" :
                      "bg-surface-mid text-ink-muted"
                    }`}>
                      {inc.severity}
                    </span>
                  </td>
                  <td className="px-5 py-3 text-ink">{inc.message}</td>
                  <td className="px-5 py-3 text-ink-muted text-xs">{new Date(inc.created_at).toLocaleString("en-IN")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Empty state */}
      {health.recent_errors.length === 0 && health.open_incidents.length === 0 && (
        <div className="bg-white rounded-card border border-border p-8 shadow-sm text-center">
          <CheckCircle2 size={32} className="text-success mx-auto mb-2" />
          <p className="text-sm text-ink-secondary">No errors or incidents. All systems healthy.</p>
        </div>
      )}
    </div>
  );
}
