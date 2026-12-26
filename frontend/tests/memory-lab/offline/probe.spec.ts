// Proves the locked tests can fail: the same requests do return data when the lab is open.
import { LAB_SECTIONS } from "../../../app/developer/(memory-lab)/memory-lab/sections";
import { expect, lab, test } from "../guard";
import { DATA, RSC, pageOnly } from "../probe";

test("the access check finds data on every page when the lab is open", async ({ request }) => {
  for (const { slug } of LAB_SECTIONS) {
    const url = lab(slug, { tenant: "kelir", run: "demo-kelir-ninai" });
    for (const headers of [{}, RSC, pageOnly(slug)]) {
      const res = await request.get(url, { headers });
      expect(res.status(), slug).toBe(200);
      expect(await res.text(), slug).toMatch(DATA);
    }
  }
});
