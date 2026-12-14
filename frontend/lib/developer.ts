import { API_URL } from "@/lib/api";
import { createClient } from "@/lib/supabase/client";

/** One request to /api/v1/developer with the developer login. Not getAuthHeaders(): that also sends the client an
 *  admin is acting for in another tab, which has no meaning here. */
export async function developerFetch<T>(path: string, init?: { method?: "POST" | "PATCH"; body?: unknown }): Promise<T> {
  const { data: { session } } = await createClient().auth.getSession();
  const res = await fetch(`${API_URL}/api/v1/developer${path}`, {
    method: init?.method,
    body: init?.body === undefined ? undefined : JSON.stringify(init.body),
    cache: "no-store",
    headers: {
      ...(session ? { Authorization: `Bearer ${session.access_token}` } : {}),
      ...(init?.body === undefined ? {} : { "Content-Type": "application/json" }),
    },
  });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : `Request failed (${res.status})`);
  }
  return res.json() as Promise<T>;
}
