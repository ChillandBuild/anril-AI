import { createServerClient } from "@supabase/ssr";
import { NextResponse, type NextRequest } from "next/server";
import { actingTenantFromCookies, dashboardUsesOperatorLogin } from "@/lib/acting";
import { DEVELOPER_AUTH_COOKIE, OPERATOR_AUTH_COOKIE, isDashboardAuthCookie, isDeveloperPath, isOperatorPath } from "@/lib/supabase/operator";

export async function middleware(request: NextRequest) {
  const isDashboardRoute = request.nextUrl.pathname.startsWith("/dashboard");
  // The Operator Console has its own login cookie, so it is refreshed (below) under that name.
  // An admin acting for a client opens /dashboard with the admin login (cookie only selects the client;
  // the backend checks the admin on every request). No acting cookie: this is all false and nothing changes.
  const hasOperatorCookie = request.cookies.getAll().some((c) => c.name.startsWith(OPERATOR_AUTH_COOKIE));
  const actingAsAdmin =
    isDashboardRoute && dashboardUsesOperatorLogin(actingTenantFromCookies(request.headers.get("cookie")), hasOperatorCookie);
  const isOperatorRoute = isOperatorPath(request.nextUrl.pathname) || actingAsAdmin;
  // null = the dashboard's login. The Developer console has its own cookie too.
  const consoleCookie = isDeveloperPath(request.nextUrl.pathname)
    ? DEVELOPER_AUTH_COOKIE
    : isOperatorRoute ? OPERATOR_AUTH_COOKIE : null;

  // Fast path: a protected route with no auth cookie at all goes straight to
  // /login without asking Supabase. (A cookie is never trusted without a check.)
  const hasAuthCookies = actingAsAdmin || request.cookies.getAll().some((c) => isDashboardAuthCookie(c.name));

  if (!hasAuthCookies && isDashboardRoute) {
    const url = request.nextUrl.clone();
    url.pathname = "/login";
    return NextResponse.redirect(url);
  }

  // An auth cookie exists: verify it. getClaims() refreshes an expired session
  // (persisting new cookies via setAll) and checks the JWT signature against the
  // project's cached public signing key (ES256), so the common case needs no
  // network round-trip. Never decode the cookie by hand and trust it: a forged,
  // unsigned token with a future "exp" would pass.
  let supabaseResponse = NextResponse.next({ request });

  const supabase = createServerClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!,
    {
      ...(consoleCookie ? { cookieOptions: { name: consoleCookie } } : {}),
      cookies: {
        getAll() {
          return request.cookies.getAll();
        },
        setAll(cookiesToSet) {
          cookiesToSet.forEach(({ name, value }) => request.cookies.set(name, value));
          supabaseResponse = NextResponse.next({ request });
          cookiesToSet.forEach(({ name, value, options }) =>
            supabaseResponse.cookies.set(name, value, options)
          );
        },
      },
    }
  );

  const { data } = await supabase.auth.getClaims();

  if (!data?.claims && isDashboardRoute) {
    const url = request.nextUrl.clone();
    url.pathname = "/login";
    return NextResponse.redirect(url);
  }

  return supabaseResponse;
}

export const config = {
  matcher: [
    "/((?!_next/static|_next/image|favicon.ico|.*\\.(?:svg|png|jpg|jpeg|gif|webp|ico|mp4|webm|mov)$).*)",
  ],
};
