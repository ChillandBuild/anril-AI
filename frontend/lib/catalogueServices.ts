import { formatPaise } from "@/app/dashboard/catalog/money";
import type { IntakePackage } from "@/app/dashboard/services/packageNodeEdits";

export interface CatalogueServiceRow {
  key: string;
  name: string;
  /** Lowest active price in paise (a package's own price, or its cheapest active option). null = no price set. */
  pricePaise: number | null;
  /** True when the price comes from options, so the row reads "from ₹X". */
  isFrom: boolean;
  priceLabel: string;
  tag: "Service";
  href: "/dashboard/services";
}

/** Prices (paise, > 0) of every active leaf under `pkg`, or of `pkg` itself when it has no active options. */
function activePrices(pkg: IntakePackage): number[] {
  const options = (pkg.options ?? []).filter((o) => o.active);
  if (options.length === 0) return pkg.amount_paise > 0 ? [pkg.amount_paise] : [];
  return options.flatMap(activePrices);
}

/** Service packages (Services tab) as read-only Catalogue rows. Active packages only; no data moves. */
export function packagesAsCatalogueRows(cfg: { packages?: IntakePackage[] | null } | null | undefined): CatalogueServiceRow[] {
  return (cfg?.packages ?? [])
    .filter((p) => p.active)
    .map((p) => {
      const hasOptions = (p.options ?? []).some((o) => o.active);
      const prices = activePrices(p);
      const pricePaise = prices.length ? Math.min(...prices) : null;
      const isFrom = hasOptions && pricePaise != null && new Set(prices).size > 1;
      const priceLabel = pricePaise == null ? "—" : isFrom ? `from ${formatPaise(pricePaise)}` : formatPaise(pricePaise);
      return { key: p.key, name: p.name || "Untitled service", pricePaise, isFrom, priceLabel, tag: "Service" as const, href: "/dashboard/services" as const };
    });
}
