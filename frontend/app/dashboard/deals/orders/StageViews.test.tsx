import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { OrderDetail } from "@/lib/api";
import { StageControl } from "./StageControl";
import { StagesEditor } from "./StagesEditor";

const stages = [
  { name: "Cutting", tell_customer: false, message: "" },
  { name: "Trial", tell_customer: true, message: "Come for {stage} of {order}" },
];
const text = (html: string) => html.replace(/<!-- -->/g, "");

describe("StagesEditor", () => {
  it("previews the filled message only for a stage that tells the customer", () => {
    const html = text(renderToStaticMarkup(<StagesEditor stages={stages} orderNumber="AST-0012" disabled={false} onChange={() => {}} />));
    expect(html).toContain("Come for Trial of AST-0012");
    expect(html).not.toContain("is now at: Cutting");
    expect(html).toContain("Add a stage");
  });
  it("stops at 6 stages and says what is wrong", () => {
    const six = Array.from({ length: 6 }, () => ({ ...stages[0] }));
    const html = text(renderToStaticMarkup(<StagesEditor stages={six} orderNumber="D-1" disabled={false} onChange={() => {}} />));
    expect(html).not.toContain("Add a stage");
    expect(html).toContain("in the list twice");
  });
});

describe("StageControl", () => {
  const at = (work_stage: unknown) => ({ settings: { working_label: "Cutting", stages }, work_stage }) as unknown as OrderDetail;
  const show = (o: OrderDetail) => text(renderToStaticMarkup(<StageControl order={o} busy={false} saving={false} onMove={() => {}} />));
  it("offers the next stage by name", () => {
    expect(show(at({ name: "Cutting", position: 0, total: 2, next: "Trial" }))).toContain("Next: Trial");
    expect(show(at(null))).toContain("Start: Cutting");
  });
  it("shows an old stage name that is no longer in settings", () => {
    const html = show(at({ name: "Dyeing", position: 1, total: 2, next: null }));
    expect(html).toContain("Dyeing");
    expect(html).not.toContain("Next:");
  });
});
