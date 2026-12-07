import { describe, expect, it } from "vitest";
import { packagesAsCatalogueRows } from "./catalogueServices";

const pkg = (over: Record<string, unknown>) => ({ key: "k", name: "N", amount_paise: 0, description: "", active: true, ...over });

describe("packagesAsCatalogueRows", () => {
  it("returns [] for an empty or missing config", () => {
    expect(packagesAsCatalogueRows({ packages: [] })).toEqual([]);
    expect(packagesAsCatalogueRows(null)).toEqual([]);
  });
  it("leaves out inactive packages", () => {
    const rows = packagesAsCatalogueRows({ packages: [pkg({ key: "a", name: "A", amount_paise: 100000 }), pkg({ key: "b", name: "B", active: false })] });
    expect(rows.map((r) => r.key)).toEqual(["a"]);
    expect(rows[0]).toMatchObject({ tag: "Service", href: "/dashboard/services", pricePaise: 100000, priceLabel: "₹1,000" });
  });
  it("shows from-price for options priced 500/800", () => {
    const rows = packagesAsCatalogueRows({
      packages: [pkg({ options: [pkg({ key: "o1", amount_paise: 50000 }), pkg({ key: "o2", amount_paise: 80000 })] })],
    });
    expect(rows[0].priceLabel).toBe("from ₹500");
    expect(rows[0].pricePaise).toBe(50000);
  });
  it("ignores inactive options and uses Indian grouping", () => {
    const rows = packagesAsCatalogueRows({
      packages: [pkg({ options: [pkg({ key: "o1", amount_paise: 10000, active: false }), pkg({ key: "o2", amount_paise: 12345600 })] })],
    });
    expect(rows[0].priceLabel).toBe("₹1,23,456");
  });
  it("shows a dash when no price is set", () => {
    expect(packagesAsCatalogueRows({ packages: [pkg({})] })[0].priceLabel).toBe("—");
  });
});
