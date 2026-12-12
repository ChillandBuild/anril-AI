import { afterEach, describe, expect, it, vi } from "vitest";

vi.hoisted(() => {
  process.env.NEXT_PUBLIC_ANRIL_FORM_TOKEN = "tok";
});

import { submitAudit, validateAudit, type AuditFields } from "./audit-request";

const OK: AuditFields = { name: "Asha", phone: "9876543210", company: "Asha Silks", website: "ashasilks.com", businessType: "Education", city: "Madurai" };

afterEach(() => vi.unstubAllGlobals());

describe("validateAudit", () => {
  it("accepts a full form", () => expect(validateAudit(OK)).toEqual({}));

  it("needs everything except the website", () => {
    const empty: AuditFields = { name: "", phone: "", company: "", website: "", businessType: "", city: "" };
    expect(Object.keys(validateAudit(empty)).sort()).toEqual(["businessType", "city", "company", "name", "phone"]);
  });

  it.each(["ashasilks.com", "www.ashasilks.in", "https://ashasilks.co.in/shop?a=1", " AshaSilks.com "])("accepts website %s", (website) => {
    expect(validateAudit({ ...OK, website }).website).toBeUndefined();
  });

  it.each(["no website", "asha", "http://", "javascript:alert(1)", `${"a".repeat(200)}.com`])("refuses website %s", (website) => {
    expect(validateAudit({ ...OK, website }).website).toBeTruthy();
  });

  it("keeps the demo form's phone rule", () => expect(validateAudit({ ...OK, phone: "12345" }).phone).toBeTruthy());
  it("caps the city", () => expect(validateAudit({ ...OK, city: "x".repeat(61) }).city).toBeTruthy());
});

describe("submitAudit", () => {
  function stub(status: number) {
    const fetchMock = vi.fn().mockResolvedValue({ ok: status === 200, status });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("window", { location: { href: "https://www.anrilaitech.com/free-ai-website-audit" }, setTimeout, clearTimeout });
    return fetchMock;
  }

  it("posts every answer to Anril's own form intake", async () => {
    const fetchMock = stub(200);
    expect(await submitAudit(OK, "")).toEqual({ ok: true });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toMatch(/\/api\/v1\/auto-messages\/in\/tok$/);
    expect(Object.fromEntries(init.body)).toEqual({
      form: "Free AI website audit", name: "Asha", phone: "9876543210", company: "Asha Silks", website: "ashasilks.com",
      business_type: "Education", city: "Madurai", event: "interested", _src: "form", _hp: "",
      page_url: "https://www.anrilaitech.com/free-ai-website-audit",
    });
  });

  it("says when there is no website yet", async () => {
    const fetchMock = stub(200);
    await submitAudit({ ...OK, website: " " }, "");
    expect(fetchMock.mock.calls[0][1].body.get("website")).toBe("No website yet");
  });

  it("explains a rate limit", async () => {
    stub(429);
    expect(await submitAudit(OK, "")).toMatchObject({ ok: false, message: expect.stringContaining("Too many tries") });
  });
});
