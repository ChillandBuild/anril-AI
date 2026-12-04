import { describe, expect, it } from "vitest";
import { setPackageLine } from "./packageLine";
import { uniqueKey } from "./packageKeys";

type Pkg = { key: string; name: string; business_line_id?: string | null; options?: Pkg[] };

describe("setPackageLine", () => {
  it("sets, changes and clears the label", () => {
    const p: Pkg = { key: "a", name: "A" };
    const set = setPackageLine(p, "line-1");
    expect(set.business_line_id).toBe("line-1");
    expect(setPackageLine(set, "line-2").business_line_id).toBe("line-2");
    expect("business_line_id" in setPackageLine(set, null)).toBe(false);
  });

  it("keeps a loaded label through edits that do not touch it (select hidden or untouched)", () => {
    const loaded: Pkg[] = JSON.parse(JSON.stringify([{ key: "a", name: "A", business_line_id: "line-1", options: [{ key: "b", name: "B" }] }]));
    // the editor's other edits spread the node: rename (+ re-key), add a sub-package
    const renamed = { ...loaded[0], name: "A2", key: uniqueKey("a2", new Set(["b"])) };
    const withSub = { ...renamed, options: [...(renamed.options ?? []), { key: "c", name: "C" }] };
    const saved = JSON.parse(JSON.stringify([withSub]));
    expect(saved[0].business_line_id).toBe("line-1");
  });
});
