import { expect, lab, test } from "../guard";

const OUT = process.env.MEMORY_LAB_SHOTS || "../docs/memory-lab/screenshots";
const PAGES: [string, string, Record<string, string>][] = [
  ["overview", "", { tenant: "kelir" }],
  ["replay-demo", "replay", { tenant: "kelir", run: "demo-kelir-ninai", case: "demo-kelir-ninai:moved-city" }],
  ["replay-tamil", "replay", { tenant: "astrotamil", run: "r3-verified.single-single", case: "r3-verified.single-single:r3-ta-01" }],
  ["traces", "traces", { tenant: "kelir", run: "demo-kelir-ninai", case: "demo-kelir-ninai:moved-city" }],
  ["evaluations", "evaluations", { tenant: "kelir", run: "demo-kelir-ninai" }],
  ["evaluation-case", "evaluations", { tenant: "kelir", run: "demo-kelir-ninai", case: "demo-kelir-ninai:moved-city" }],
  ["evaluations-playground", "evaluations", { tenant: "kelir", run: "hist-51.anbu_real" }],
  ["engines-demo", "engines", { tenant: "kelir", run: "demo-kelir-ninai", other: "demo-kelir-mem0" }],
  ["engines-real", "engines", { tenant: "astrotamil", run: "r3-verified.single-single" }],
  ["models-writer", "models", { tenant: "kelir", run: "demo-kelir-ninai", other: "demo-kelir-writer_b" }],
  ["cost-blocked", "cost", { tenant: "kelir", run: "demo-kelir-blocked" }],
  ["config", "config", { tenant: "kelir" }],
  ["health", "health", { tenant: "kelir", run: "demo-kelir-blocked" }],
  ["inspector-mem0", "inspector", { tenant: "kelir", run: "demo-kelir-mem0" }],
];
for (const [name, slug, q] of PAGES) {
  test(`screenshot ${name}`, async ({ page }) => {
    await page.goto(lab(slug, q));
    await page.waitForLoadState("networkidle");
    await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true });
  });
}

for (const [name, slug, q] of PAGES) {
  test(`phone: ${name} never scrolls sideways`, async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await page.goto(lab(slug, q));
    await page.waitForLoadState("networkidle");
    const wide = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    await page.screenshot({ path: `${OUT}/phone-${name}.png` });
    expect(wide).toBeLessThanOrEqual(0);
  });
}
