import { API_URL } from "@/lib/api";

/**
 * Asks the backend whether this login may open a console. The backend decides and checks again on every
 * request; this only picks what to show. "unreachable" is a server problem, not a refusal.
 */
export type ConsoleName = "operator" | "developer";
export type ConsoleAccess = "ok" | "denied" | "unreachable";

const YES: Record<ConsoleName, string> = { operator: "is_system_admin", developer: "is_developer" };

export async function checkConsoleAccess(
  name: ConsoleName,
  token: string | undefined,
  timeoutMs?: number,
): Promise<ConsoleAccess> {
  if (!token) return "denied";
  try {
    const res = await fetch(`${API_URL}/api/v1/${name}/me`, {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
      signal: timeoutMs ? AbortSignal.timeout(timeoutMs) : undefined,
    });
    if (res.status === 401 || res.status === 403) return "denied";
    if (!res.ok) return "unreachable";
    return (await res.json())[YES[name]] === true ? "ok" : "denied";
  } catch {
    return "unreachable";
  }
}
