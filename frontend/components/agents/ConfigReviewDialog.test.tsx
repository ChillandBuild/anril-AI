import { isValidElement, type ReactElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/supabase/client", () => ({ createClient: () => ({ auth: {} }) }));

import type { ConfigReview, ConfigReviewRow } from "@/lib/configChangesApi";
import { ConfigReviewBody, ConfigReviewFooter } from "@/components/agents/ConfigReviewDialog";
import { KEEP_MEMORY_TEXT, MIGRATION_TEXT, confirmLabel, dialogTitle, type ReviewState } from "@/components/agents/configChanges";

const row = (field: ConfigReviewRow["field"], label: string, changed: boolean): ConfigReviewRow => ({
  field, label, changed, current: { id: "a", name: `${label} old` },
  proposed: { id: "b", name: field === "embedding" ? "Unchanged" : `${label} new` },
  current_price: { input_per_million_usd: 0.1, output_per_million_usd: 0.4 }, proposed_price: null,
});
const review: ConfigReview = {
  character: { id: "c1", name: "Meera" }, business_name: "Lotus Clinic", base_version: 2, summary: "",
  rows: [row("engine", "Memory engine", false), row("writer", "Memory writer", false), row("reply", "Reply model", true), row("embedding", "Embedding", false)],
  changed: ["reply"], blockers: [], can_apply: true, memory: { compatible: true, message: "Memories stay." },
  migration_needed: false, notes: ["A note."],
};
const ready = (extra: Partial<ConfigReview> = {}): ReviewState => ({ phase: "ready", review: { ...review, ...extra }, error: "" });
const body = (state: ReviewState) => renderToStaticMarkup(<ConfigReviewBody state={state} onRetry={() => {}} />);

type Button = ReactElement<{ disabled?: boolean; onClick: () => void; children: ReactNode }>;
function buttons(state: ReviewState, onCancel = () => {}, onConfirm = () => {}) {
  const tree = ConfigReviewFooter({ kind: "apply", state, onCancel, onConfirm }) as ReactElement<{ children: ReactNode[] }>;
  return tree.props.children.filter(isValidElement) as Button[];
}

describe("review dialog", () => {
  it("has the headings and buttons", () => {
    expect(dialogTitle("apply", "Meera")).toBe("Apply changes to Meera?");
    expect(dialogTitle("restore", "Meera")).toBe("Restore these settings for Meera?");
    expect(confirmLabel("restore")).toBe("Confirm and restore");
    expect(buttons(ready()).map((b) => b.props.children)).toEqual(["Cancel", "Confirm and apply"]);
  });

  it("highlights only the changed row, in words too", () => {
    const html = body(ready());
    expect(html.match(/data-changed="true"/g)).toHaveLength(1);
    expect(html).toMatch(/data-row="reply" data-changed="true"/);
    expect(html.match(/>Changed</g)).toHaveLength(2); // table and phone card
    for (const text of ["Lotus Clinic", KEEP_MEMORY_TEXT, "Memories stay.", "A note.", "Unchanged", "sm:hidden"]) expect(html).toContain(text);
    expect(html).toContain("$0.10 in / $0.40 out per million tokens");
    expect(html).toContain("Price not listed");
    expect(html).not.toContain("$0.00");
  });

  it("disables confirm for blockers and migration", () => {
    const blocked = ready({ can_apply: false, blockers: [{ code: "x", message: "That model is off." }] });
    expect(body(blocked)).toContain("That model is off.");
    expect(buttons(blocked)[1].props.disabled).toBe(true);
    const migrate = ready({ migration_needed: true });
    expect(body(migrate)).toContain(MIGRATION_TEXT);
    expect(buttons(migrate)[1].props.disabled).toBe(true);
  });

  it("cancel does not confirm", () => {
    const cancel = vi.fn();
    const confirm = vi.fn();
    buttons(ready(), cancel, confirm)[0].props.onClick();
    expect(cancel).toHaveBeenCalledOnce();
    expect(confirm).not.toHaveBeenCalled();
  });

  it("blocks both buttons' changes while loading and saving", () => {
    const loading: ReviewState = { phase: "loading", review: null, error: "" };
    expect(body(loading)).toContain('aria-busy="true"');
    expect(buttons(loading)[1].props.disabled).toBe(true);
    const saving: ReviewState = { ...ready(), phase: "saving" };
    expect(buttons(saving).map((b) => b.props.disabled)).toEqual([true, true]);
  });

  it("offers Try again after a load error", () => {
    expect(body({ phase: "failed", review: null, error: "Nope" })).toContain("Try again");
  });

  it("uses plain copy", () => {
    expect(body(ready())).not.toMatch(/Aira|Release B|Mem0 OSS/);
  });
});
