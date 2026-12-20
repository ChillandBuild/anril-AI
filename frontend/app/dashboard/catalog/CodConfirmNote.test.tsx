import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { CodConfirmNote } from "./OnlineShopTab";

const LINK = 'href="/dashboard/templates/setup?focus=cod_confirm"';

describe("CodConfirmNote", () => {
  it.each([
    ["MISSING", "WhatsApp hasn&#x27;t got your Confirm message yet."],
    ["REJECTED", "WhatsApp refused your Confirm message."],
    ["PAUSED", "WhatsApp paused or turned off your Confirm message."],
  ])("%s: says so and links to Set up templates, never asks to press Save", (status, text) => {
    const html = renderToStaticMarkup(<CodConfirmNote status={status} canTemplates />);
    expect(html).toContain(text);
    expect(html).toContain(LINK);
    expect(html).not.toContain("Press Save");
    expect(html).toContain("get a call from you to confirm");
  });

  it("PENDING: says WhatsApp is checking, with no link", () => {
    const html = renderToStaticMarkup(<CodConfirmNote status="PENDING" canTemplates />);
    expect(html).toContain("WhatsApp is checking your Confirm message.");
    expect(html).not.toContain(LINK);
  });

  it("shows no link to people who can't manage templates", () => {
    expect(renderToStaticMarkup(<CodConfirmNote status="MISSING" canTemplates={false} />)).not.toContain(LINK);
  });
});
