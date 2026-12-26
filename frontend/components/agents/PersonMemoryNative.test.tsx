import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { GraphLockNote, ProfileSnapshot } from "@/components/agents/PersonMemory";

// The "Derived profile locked / Phase 5" panel and the graph lock note describe the new memory's roadmap. A
// card-memory character (every live one today) does not show them.
describe("new-memory-only panels on Customer memories", () => {
  it("are hidden for a card-memory character", () => {
    expect(renderToStaticMarkup(<ProfileSnapshot native={false} count={3} />)).toBe("");
    expect(renderToStaticMarkup(<GraphLockNote native={false} />)).toBe("");
  });

  it("show for a new-memory character", () => {
    expect(renderToStaticMarkup(<ProfileSnapshot native count={3} />)).toContain("Derived profile locked");
    expect(renderToStaticMarkup(<ProfileSnapshot native count={3} />)).toContain("3 stored memories");
    expect(renderToStaticMarkup(<GraphLockNote native />)).toContain("Phase 5");
  });
});
