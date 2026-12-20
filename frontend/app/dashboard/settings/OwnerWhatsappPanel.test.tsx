import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { AlertsNotApprovedNote } from "./OwnerWhatsappPanel";

describe("AlertsNotApprovedNote", () => {
  it("says alerts wait for approval and links to Set up templates for people who may set them up", () => {
    const html = renderToStaticMarkup(<AlertsNotApprovedNote canTemplates />);
    expect(html).toContain("until WhatsApp approves 3 alert messages");
    expect(html).toContain('href="/dashboard/templates/setup?focus=owner_customer_waiting"');
    expect(html).toContain("Set up in Templates →");
  });

  it("shows no link to people who can't manage templates", () => {
    const html = renderToStaticMarkup(<AlertsNotApprovedNote canTemplates={false} />);
    expect(html).not.toContain("href=");
    expect(html).toContain("Ask the owner to set them up in Templates.");
  });
});
