"use client";

import Link from "next/link";
import useSWR from "swr";
import { ChevronRight, Sparkles } from "lucide-react";
import { apiFetch } from "@/lib/api";
import { packagesAsCatalogueRows } from "@/lib/catalogueServices";
import type { IntakePackage } from "../services/packageNodeEdits";
import { useAuthRole } from "../contexts/AuthRoleContext";

/**
 * Service packages next to the products, so one page shows everything the business sells.
 * Read-only: the Services tab stays the editor. Shows nothing when there are no packages,
 * when the person can't open Services, or when the fetch fails (never an error banner).
 */
export function ServiceRows() {
  const { role, permissions } = useAuthRole();
  const canSee = role === "owner" || permissions.includes("services.view") || permissions.includes("settings.view");
  const { data } = useSWR(
    canSee ? "catalogue/service-packages" : null,
    () => apiFetch<{ packages?: IntakePackage[] }>("/api/v1/settings/intake-config"),
    { revalidateOnFocus: false, shouldRetryOnError: false }
  );
  const rows = packagesAsCatalogueRows(data);
  if (rows.length === 0) return null;

  return (
    <section aria-label="Services you sell" className="overflow-hidden rounded-card border border-border bg-white shadow-sm">
      <div className="flex items-center justify-between gap-3 border-b border-border bg-surface-low px-4 py-3">
        <p className="inline-flex items-center gap-2 font-mono text-[11px] font-semibold uppercase tracking-wider text-ink-muted">
          <Sparkles size={13} aria-hidden /> Services you sell
          <span className="tabular-nums opacity-70">{rows.length}</span>
        </p>
        <Link href="/dashboard/services" className="text-[13px] font-semibold text-primary">
          Edit in Services
        </Link>
      </div>
      <ul className="divide-y divide-border">
        {rows.map((row) => (
          <li key={row.key}>
            <Link href={row.href} className="flex min-h-12 items-center gap-3 px-4 py-2.5 transition-colors hover:bg-surface-low">
              <span className="min-w-0 flex-1 truncate text-sm font-semibold text-ink">{row.name}</span>
              <span className="shrink-0 rounded-full bg-primary/10 px-2 py-0.5 text-[10px] font-bold uppercase text-primary">{row.tag}</span>
              <span className="w-24 shrink-0 text-right text-sm font-bold tabular-nums text-ink">{row.priceLabel}</span>
              <ChevronRight size={14} className="shrink-0 text-ink-muted" aria-hidden />
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
