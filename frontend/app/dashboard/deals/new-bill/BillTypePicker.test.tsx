import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { BillTypePicker } from "./BillTypePicker";

describe("BillTypePicker", () => {
  it("disables the GST option and shows the amber note with an Add GSTIN link when no GSTIN is set", () => {
    const html = renderToStaticMarkup(<BillTypePicker billType="simple" onChange={() => {}} gstinSet={false} gstType="regular" />);
    expect(html).toMatch(/<button[^>]*disabled[^>]*>GST bill<\/button>/);
    expect(html).not.toMatch(/<button[^>]*disabled[^>]*>Simple bill<\/button>/);
    expect(html).toContain("GST bills need your GSTIN.");
    expect(html).toContain('href="/dashboard/settings/account"');
    expect(html).toContain("Add GSTIN");
  });

  it("leaves both options on and shows no note when the GSTIN is set", () => {
    const html = renderToStaticMarkup(<BillTypePicker billType="gst" onChange={() => {}} gstinSet gstType="regular" />);
    expect(html).not.toContain("disabled");
    expect(html).not.toContain("Add GSTIN");
  });
  it.each(["none", "composition"] as const)("a %s shop gets Simple bills only, with no Add GSTIN note", (gstType) => {
    const html = renderToStaticMarkup(<BillTypePicker billType="simple" onChange={() => {}} gstinSet={false} gstType={gstType} />);
    expect(html).toMatch(/<button[^>]*disabled[^>]*>GST bill<\/button>/);
    expect(html).not.toContain("Add GSTIN");
    expect(html).toContain("Your shop doesn&#x27;t charge GST, so every bill is a Simple bill.");
  });
});
