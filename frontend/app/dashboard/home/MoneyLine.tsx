import Link from "next/link";
import { ChevronRight, IndianRupee } from "lucide-react";
import { cn } from "@/lib/utils";
import { moneyLine, type MoneyLineNumbers } from "./todayLayout";

/**
 * Home's one money line: "₹12,400 in today · ₹3,200 still to collect · Orders ›". The full cards live on
 * Orders. Draws nothing when the person may not see money (numbers is null).
 */
export function MoneyLine({ numbers, className }: { numbers: MoneyLineNumbers | null; className?: string }) {
  const text = moneyLine(numbers);
  if (!text) return null;
  return (
    <Link
      href="/dashboard/deals"
      aria-label={`${text}. Open Orders`}
      className={cn(
        "flex min-h-11 items-center gap-2.5 rounded-xl border border-border bg-white px-3.5 py-2 text-ink shadow-sm transition-colors hover:border-slate-300 active:bg-surface-mid",
        className,
      )}
    >
      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-emerald-50 text-emerald-700" aria-hidden>
        <IndianRupee size={14} />
      </span>
      <span className="min-w-0 flex-1 font-body text-sm font-bold leading-snug tabular-nums">{text}</span>
      <span className="flex shrink-0 items-center font-label text-xs font-bold text-primary-700">
        Orders
        <ChevronRight size={14} aria-hidden />
      </span>
    </Link>
  );
}
