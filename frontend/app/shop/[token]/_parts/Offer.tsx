import { endsWords, rupees } from "@/lib/shopApi";

/** The price before the offer, struck out (Offers). Nothing when not on offer. */
export function WasPrice({ paise, className = "" }: { paise?: number | null; className?: string }) {
  if (!paise) return null;
  return <s className={`font-medium tabular-nums text-[#7A8581] ${className}`} aria-label={`was ${rupees(paise)}`}>{rupees(paise)}</s>;
}

/** "Ends Mon 2 Nov" under a sale price. */
export function SaleEnds({ iso, className = "" }: { iso?: string | null; className?: string }) {
  const words = endsWords(iso);
  return words ? <p className={`text-[12px] font-semibold text-[#A1321F] ${className}`}>{words}</p> : null;
}
