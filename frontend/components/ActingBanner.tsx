"use client";
import { useEffect, useState } from "react";
import { currentActingTenant, stopActing } from "@/lib/acting";
import { clearRoleCache, useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";

/** Shown only while an Anril admin is acting for a client. Renders nothing for everyone else. */
export function ActingBanner() {
  const { tenantName } = useAuthRole();
  const [tenantId, setTenantId] = useState<string | null>(null);

  useEffect(() => { setTenantId(currentActingTenant()); }, []);
  if (!tenantId) return null;

  const exit = () => {
    stopActing();
    clearRoleCache();
    window.location.href = `/operator/client/${tenantId}`;
  };

  return (
    <div className="sticky top-14 z-40 flex items-center gap-3 bg-amber-100 px-3 py-2 md:top-16 md:px-5" role="status">
      <p className="min-w-0 flex-1 truncate text-sm font-semibold text-amber-900">
        Acting as admin for {tenantName ?? "this client"}. Changes you save here are logged.
      </p>
      <button type="button" onClick={exit} className="rounded-lg bg-amber-900 px-3 py-1 text-xs font-bold text-white">
        Exit
      </button>
    </div>
  );
}
