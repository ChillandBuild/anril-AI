// Only imported by Next server components and the read-only route.
import { createDeveloperClient } from "@/lib/supabase/server";
import { parsePage, validCursor, type ClientChoice } from "./live";

export function enabled() {
  return process.env.MEMORY_LAB === "developer" && process.env.MEMORY_LAB_LIVE === "1";
}

function backend(): URL {
  const url = new URL(process.env.NEXT_PUBLIC_API_URL || "");
  const loopback = url.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
  if ((!loopback && url.protocol !== "https:") || url.username || url.password || url.pathname !== "/" ||
      url.search || url.hash) throw Error("Invalid backend origin");
  return new URL("/api/v1/developer/memory-lab/events", url);
}

export function clientsFor(userId: string): ClientChoice[] {
  if (!enabled() || !userId) return [];
  let config;
  try {
    config = JSON.parse(process.env.MEMORY_LAB_LIVE_TENANTS || "{}");
  } catch {
    return [];
  }
  if (!config || !Object.hasOwn(config, userId)) return [];
  const clients = config[userId];
  if (!clients || typeof clients !== "object" || Array.isArray(clients)) return [];
  return Object.entries(clients).flatMap(([id, label]) =>
    /^[a-zA-Z0-9_.-]{1,128}$/.test(id) && typeof label === "string" && label.trim() && label.length <= 100
      ? [{id, label}] : []);
}

function response(status: number, data: unknown = {}) {
  return Response.json(data, {status, headers: {"Cache-Control":"private, no-store", "Vary":"Cookie"}});
}

export async function events(request: Request) {
  if (!enabled()) return response(404);
  const query = new URL(request.url).searchParams;
  const tenant = query.get("tenant_id") ?? "";
  const after = query.get("after") ?? "0";
  const limit = query.get("limit") ?? "100";
  if (Array.from(query.keys()).some(k => !["tenant_id","after","limit"].includes(k) || query.getAll(k).length !== 1)
    || !validCursor(after) || !/^[1-9]\d{0,2}$/.test(limit) || Number(limit) > 200 ||
    !/^[a-zA-Z0-9_.-]{1,128}$/.test(tenant)) return response(422);
  try {
    const {auth} = await createDeveloperClient();
    const {data:{user}} = await auth.getUser();
    if (!user) return response(401);
    if (!clientsFor(user.id).some(c => c.id === tenant)) return response(403);
    const {data:{session}} = await auth.getSession();
    if (!session?.access_token || session.user.id !== user.id) return response(401);
    const url = backend();
    url.search = new URLSearchParams({tenant_id: tenant, after, limit}).toString();
    // The developer router checks the bearer and tenant-specific reader list on every request.
    const res = await fetch(url, {
      headers: {Authorization: "Bearer " + session.access_token},
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(8000)]),
      cache:"no-store", redirect:"error",
    });
    if (!res.ok) return response([401,403,404,422,503,504].includes(res.status) ? res.status : 503);
    const page = parsePage(await res.json().catch(() => null), tenant, after, Number(limit));
    return page ? response(200, page) : response(502);
  } catch (e) {
    return response(e instanceof Error && e.name === "TimeoutError" ? 504 : 503);
  }
}
