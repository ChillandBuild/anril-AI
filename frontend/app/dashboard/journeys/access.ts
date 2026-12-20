"use client";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";

/** journeys.view to read, journeys.manage to change (manage implies view, as on the server). */
export function useJourneyAccess(): { loading: boolean; canView: boolean; canManage: boolean } {
  const { role, permissions, loading } = useAuthRole();
  const owner = role === "owner";
  const canManage = owner || permissions.includes("journeys.manage");
  return { loading, canManage, canView: canManage || permissions.includes("journeys.view") };
}
