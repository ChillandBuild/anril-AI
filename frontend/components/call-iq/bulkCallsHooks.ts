"use client";
import { useEffect, useState } from "react";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import { canManageBulkCalls } from "@/lib/callIqApi";

/** False for view-only staff: they see campaigns and results, not the buttons that ring people or change things. */
export function useCanManageBulkCalls(): boolean {
  const { role, permissions } = useAuthRole();
  return canManageBulkCalls(role, permissions);
}

/** The value once typing has paused, so a search box does not ask the server on every key. */
export function useDebounced(value: string, ms = 350): string {
  const [late, setLate] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setLate(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return late;
}
