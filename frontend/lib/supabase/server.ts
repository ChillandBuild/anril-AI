import { createServerClient } from "@supabase/ssr";
import { cookies } from "next/headers";
import { ACTING_COOKIE, dashboardUsesOperatorLogin, validActingTenant } from "../acting";
import { DEVELOPER_AUTH_COOKIE, OPERATOR_AUTH_COOKIE } from "./operator";

export async function createClient() {
  // An admin acting for a client reads the dashboard with the admin login (see lib/acting.ts).
  const store = await cookies();
  const acting = validActingTenant(store.get(ACTING_COOKIE)?.value);
  const hasOperatorCookie = store.getAll().some((c) => c.name.startsWith(OPERATOR_AUTH_COOKIE));
  return build(dashboardUsesOperatorLogin(acting, hasOperatorCookie) ? OPERATOR_AUTH_COOKIE : null);
}

/** The Operator Console's own login (separate cookie from the dashboard's). */
export async function createOperatorClient() {
  return build(OPERATOR_AUTH_COOKIE);
}

/** The Developer console's own login. */
export async function createDeveloperClient() {
  return build(DEVELOPER_AUTH_COOKIE);
}

/** cookieName null = the dashboard's login (Supabase's default name). */
async function build(cookieName: string | null) {
  const cookieStore = await cookies();
  return createServerClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!,
    {
      ...(cookieName ? { cookieOptions: { name: cookieName } } : {}),
      cookies: {
        getAll() {
          return cookieStore.getAll();
        },
        setAll(cookiesToSet) {
          try {
            cookiesToSet.forEach(({ name, value, options }) =>
              cookieStore.set(name, value, options)
            );
          } catch {
            // setAll called from Server Component — middleware handles refresh
          }
        },
      },
    }
  );
}
