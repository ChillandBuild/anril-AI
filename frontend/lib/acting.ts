// Admin "act for this client": an Anril admin opens a client's own dashboard as that client's owner.
// The cookie only SELECTS the client. The backend (get_tenant_and_role) checks on every request that the
// caller is a system admin, so a forged cookie gives a non-admin nothing (403). Without the cookie
// nothing in the dashboard changes.

export const ACTING_COOKIE = "anril-acting-tenant";
export const ACTING_HEADER = "X-Acting-Tenant";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function validActingTenant(value: string | null | undefined): string | null {
  return value && UUID.test(value) ? value : null;
}

/** The client being acted for, from a cookie string (document.cookie or a Cookie header). */
export function actingTenantFromCookies(cookieString: string | null | undefined): string | null {
  if (!cookieString) return null;
  for (const part of cookieString.split(";")) {
    const [name, ...rest] = part.trim().split("=");
    if (name === ACTING_COOKIE) {
      const value = rest.join("=");
      return UUID.test(value) ? value : null;
    }
  }
  return null;
}

export function actingHeaders(tenantId: string | null): Record<string, string> {
  return tenantId ? { [ACTING_HEADER]: tenantId } : {};
}

/** Dashboard pages read the operator (admin) login instead of the client login while acting. */
export function dashboardUsesOperatorLogin(actingTenant: string | null, hasOperatorCookie: boolean): boolean {
  return actingTenant !== null && hasOperatorCookie;
}

/** Browser only. */
export function currentActingTenant(): string | null {
  return typeof document === "undefined" ? null : actingTenantFromCookies(document.cookie);
}

export function startActing(tenantId: string): void {
  if (!UUID.test(tenantId)) return;
  document.cookie = `${ACTING_COOKIE}=${tenantId}; path=/; max-age=28800; SameSite=Lax`; // 8 hours, then it clears itself
}

export function stopActing(): void {
  document.cookie = `${ACTING_COOKIE}=; path=/; max-age=0; SameSite=Lax`;
}
