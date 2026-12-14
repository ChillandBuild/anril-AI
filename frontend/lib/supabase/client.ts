import { createBrowserClient } from "@supabase/ssr";
import { currentActingTenant } from "../acting";
import { DEVELOPER_AUTH_COOKIE, OPERATOR_AUTH_COOKIE, isDeveloperPath, isOperatorPath } from "./operator";

// One client per login, kept for the whole visit. isSingleton: false because the library otherwise returns the
// first client it made for every later call, whatever its cookie: moving from /dashboard to /operator without a
// full page load would then sign the admin in under the client's cookie.
const clients = new Map<string | null, ReturnType<typeof createBrowserClient>>();

/** cookieName null = the dashboard's login (Supabase's default name). */
function clientFor(cookieName: string | null) {
  let client = clients.get(cookieName);
  if (!client) {
    client = createBrowserClient(process.env.NEXT_PUBLIC_SUPABASE_URL!, process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!, {
      auth: { experimental: { passkey: true } },
      isSingleton: false,
      ...(cookieName ? { cookieOptions: { name: cookieName } } : {}),
    });
    clients.set(cookieName, client);
  }
  return client;
}

export type LoginScope = "dashboard" | "operator";

// Set by the one page that serves both sides (the Claude consent screen), which must pick the login
// by which connector is asking and not by its address. null = go by the address.
let forcedScope: LoginScope | null = null;

export function setLoginScope(scope: LoginScope | null) {
  forcedScope = scope;
}

function wantsOperator(): boolean {
  if (forcedScope) return forcedScope === "operator";
  if (typeof window !== "undefined" && isOperatorPath(window.location.pathname)) return true;
  // An admin acting for a client reads the dashboard with the admin login (see lib/acting.ts).
  return currentActingTenant() !== null;
}

/**
 * The Supabase client for the page being shown: pages under /operator get the operator login,
 * pages under /developer the developer login, everything else gets the dashboard login (see ./operator.ts for why they are kept apart).
 */
export function createClient() {
  // First: an admin may still be acting for a client in another tab, which must not change this login.
  if (!forcedScope && typeof window !== "undefined" && isDeveloperPath(window.location.pathname)) {
    return clientFor(DEVELOPER_AUTH_COOKIE);
  }
  return clientFor(wantsOperator() ? OPERATOR_AUTH_COOKIE : null);
}
