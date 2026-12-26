// Server only. Every Memory Lab layout, page and route calls requireMemoryLab() itself: a layout alone does not
// protect a page's data, because Next can render a page without re-running its layout.
import { headers } from "next/headers";
import { notFound, redirect } from "next/navigation";
import { checkConsoleAccess } from "@/lib/console-access";
import { createDeveloperClient } from "@/lib/supabase/server";
import { memoryLabAccess } from "./access";

export type LabViewer = { mode: "offline" | "developer"; email: string; userId?: string };

/** Returns the viewer, or null when the backend cannot confirm the login. Anyone else never gets past here. */
export async function requireMemoryLab(): Promise<LabViewer | null> {
  const h = await headers();
  const decision = memoryLabAccess({
    mode: process.env.MEMORY_LAB,
    nodeEnv: process.env.NODE_ENV,
    hosted: Boolean(process.env.VERCEL || process.env.RENDER),
    host: h.get("host"),
    forwardedHost: h.get("x-forwarded-host"),
    forwardedFor: h.get("x-forwarded-for"),
  });
  if (decision === "disabled") notFound();
  if (decision === "offline") return { mode: "offline", email: "Offline developer (this computer only)" };

  // The same check as the Developer console: its own login, then the backend's developers table.
  const supabase = await createDeveloperClient();
  const { data: { user } } = await supabase.auth.getUser();
  if (!user) redirect("/developer/login");
  const { data: { session } } = await supabase.auth.getSession();
  const access = await checkConsoleAccess("developer", session?.access_token, 8000);
  if (access === "denied") redirect("/developer/login");
  if (access === "unreachable") return null;
  return { mode: "developer", userId: user.id, email: user.email || "" };
}
