import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
vi.mock("@/lib/supabase/client", () => ({ createClient: () => ({ auth: {} }) }));
import { FactList } from "./PersonMemory";
import type { CompanionMemoryFact } from "@/lib/api";

const fact: CompanionMemoryFact = { id: "1", text: "Likes tea", section: "preferences", valid_from: null, valid_to: null, status: "active", learned_by: "conversation" };
const render = (native: boolean) => renderToStaticMarkup(<FactList facts={[fact]} native={native} characterId="c" externalUserId="u" onDelete={() => {}} onReload={() => {}} />);
describe("fact actions", () => {
  it("offers accessible edit and history only for native memory", () => {
    expect(render(true)).toContain('aria-label="Edit fact: Likes tea"');
    expect(render(true)).toContain('aria-label="History for fact: Likes tea"');
    expect(render(false)).not.toContain('aria-label="Edit fact:');
    expect(render(false)).not.toContain('aria-label="History for fact:');
  });
});
