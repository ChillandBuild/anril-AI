import { describe, expect, it } from "vitest";
import { ACTING_COOKIE, actingHeaders, actingTenantFromCookies, dashboardUsesOperatorLogin } from "./acting";

const T = "00000000-0000-0000-0000-0000000000b2";

describe("acting for a client (admin)", () => {
  it("reads the tenant from the cookie string", () => {
    expect(actingTenantFromCookies(`a=1; ${ACTING_COOKIE}=${T}; b=2`)).toBe(T);
  });

  it("ignores a missing or malformed cookie", () => {
    expect(actingTenantFromCookies("")).toBeNull();
    expect(actingTenantFromCookies(`${ACTING_COOKIE}=not-a-uuid`)).toBeNull();
    expect(actingTenantFromCookies(`x${ACTING_COOKIE}=${T}`)).toBeNull();
    expect(actingTenantFromCookies(null)).toBeNull();
  });

  it("sends the X-Acting-Tenant header only while acting", () => {
    expect(actingHeaders(T)).toEqual({ "X-Acting-Tenant": T });
    expect(actingHeaders(null)).toEqual({});
  });

  it("dashboard pages use the operator login only while acting, and only with the operator cookie", () => {
    expect(dashboardUsesOperatorLogin(T, true)).toBe(true);
    expect(dashboardUsesOperatorLogin(null, true)).toBe(false);
    expect(dashboardUsesOperatorLogin(T, false)).toBe(false);
  });
});
