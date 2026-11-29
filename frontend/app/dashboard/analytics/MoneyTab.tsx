"use client";

import { useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Receipt } from "lucide-react";
import { downloadAccountantFile, formatRupees, previousMonth, type MoneyReport } from "@/lib/reportsApi";
import { COSTS_HIDDEN_NOTE, OWNER_ONLY_TEXT, costsWereHidden } from "@/lib/costPrivacy";
import { useAuthRole } from "../contexts/AuthRoleContext";
import { accountantMonthFromParam } from "./accountantMonth";
import { PeriodMetrics } from "./PeriodMetrics";
import { ReportFrame } from "./ReportFrame";
import { ErrorBox, PlainNote, SectionCard } from "./reportsUi";

const MONEY_LABELS: Record<string, string> = {
  sales_paise: "Sales (before GST)",
  avg_bill_paise: "Average bill (before GST)",
  discounts_paise: "Discounts given",
  refunds_paise: "Refunds",
  cost_paise: "Cost of items",
  expenses_paise: "Expenses",
  profit_paise: "Profit",
  gst_collected_paise: "GST you collected",
  gst_paid_paise: "GST you paid",
  still_to_collect_paise: "Still to collect",
  cash_short_paise: "Cash short at day close",
  owed_to_suppliers_paise: "Owed to suppliers",
};

const MONEY_HINTS: Record<string, string> = {
  still_to_collect_paise: "Orders waiting for payment",
  owed_to_suppliers_paise: "Bills not paid yet",
};

export function AccountantFile({ startOpen }: { startOpen: boolean }) {
  const [open, setOpen] = useState(startOpen);
  const params = useSearchParams();
  const [month, setMonth] = useState(() => accountantMonthFromParam(params.get("month"), previousMonth()));
  const [busyFormat, setBusyFormat] = useState<"xlsx" | "pdf" | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  // "Only I can see cost price and profit": the accountant file is all amounts, so it stays with the owner.
  const { costsOwnerOnly } = useAuthRole();

  const go = async (format: "xlsx" | "pdf") => {
    if (!/^\d{4}-\d{2}$/.test(month)) {
      setErr("Pick a month first.");
      return;
    }
    setBusy(true);
    setBusyFormat(format);
    setErr(null);
    try {
      await downloadAccountantFile(month, format);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "The file did not download. Try again.");
    } finally {
      setBusy(false);
      setBusyFormat(null);
    }
  };

  return (
    <div data-print-hide className="space-y-3">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="flex items-center gap-2 rounded-xl bg-primary px-4 py-2.5 font-label text-sm font-bold text-white shadow-sm hover:bg-primary/90"
      >
        <Receipt size={16} /> For your accountant
      </button>
      {open && (
        <div className="space-y-3 rounded-2xl bg-white p-4 ring-1 ring-surface-mid">
          <p className="font-body text-sm text-on-surface">
            One file for the month (Excel or PDF, same numbers): sales to businesses and to customers, credit notes, purchases, expenses and how you were paid.
          </p>
          {costsOwnerOnly && <p className="font-body text-sm font-semibold text-[#556274]">{OWNER_ONLY_TEXT}</p>}
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1 font-label text-xs font-bold text-[#556274]">
              Month
              <input
                type="month"
                value={month}
                onChange={(e) => setMonth(e.target.value)}
                className="h-10 rounded-xl border border-surface-mid bg-white px-3 font-body text-sm text-on-surface focus:outline-none focus:ring-2 focus:ring-primary-200"
              />
            </label>
            <button
              type="button"
              onClick={() => go("xlsx")}
              disabled={busy || costsOwnerOnly}
              className="h-10 rounded-xl bg-primary px-4 font-label text-xs font-bold text-white hover:bg-primary/90 disabled:opacity-40"
            >
              {busyFormat === "xlsx" ? "Getting the file…" : "Excel"}
            </button>
            <button
              type="button"
              onClick={() => go("pdf")}
              disabled={busy || costsOwnerOnly}
              className="h-10 rounded-xl bg-primary px-4 font-label text-xs font-bold text-white hover:bg-primary/90 disabled:opacity-40"
            >
              {busyFormat === "pdf" ? "Getting the file…" : "PDF"}
            </button>
          </div>
          {err && <ErrorBox message={err} />}
        </div>
      )}
    </div>
  );
}

export function MoneyTab({
  query, onMoneyHidden, accountant,
}: {
  query: string | null;
  onMoneyHidden: (hidden: boolean) => void;
  accountant: boolean;
}) {
  const { costsOwnerOnly } = useAuthRole();
  return (
    <div className="space-y-5">
      <AccountantFile startOpen={accountant} />
      <ReportFrame<MoneyReport> tab="money" query={query} onMoneyHidden={onMoneyHidden}>
        {(data, tools) => {
          const cov = data.cost_coverage;
          // The owner keeps cost price and profit to themselves: say so, instead of "add cost prices".
          const profitHidden = costsOwnerOnly && costsWereHidden(data);
          const noCosts = !profitHidden && (data.has_cost_prices === false || (!!cov && cov.total > 0 && cov.with_cost === 0));
          return (
            <div className="space-y-5">
              {data.scope === "month" && (
                <PlainNote>Profit and expenses are for {data.scope_label || "this month"}, not only the days you picked.</PlainNote>
              )}
              {profitHidden && <PlainNote>{COSTS_HIDDEN_NOTE}</PlainNote>}
              {noCosts && (
                <PlainNote>
                  Add cost prices to items to see real profit.{" "}
                  <Link href="/dashboard/catalog" className="font-bold underline">Open items</Link>
                </PlainNote>
              )}
              <SectionCard title="Your money" hint={data.scope_label}>
                <PeriodMetrics report={data} tools={tools} labels={MONEY_LABELS} hints={MONEY_HINTS} />
                {(data.discounted_orders ?? 0) > 0 && (
                  <p className="mt-3 font-label text-xs text-[#556274]">Only discounts typed on the bill are counted.</p>
                )}
              </SectionCard>
              {data.payment_split && data.payment_split.length > 0 && (
                <SectionCard title="How they paid" hint="Money received, paid back and what is left, by way of paying.">
                  <ul className="divide-y divide-surface-mid">
                    {data.payment_split.map((r) => (
                      <li key={r.method} className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-4 gap-y-1 py-2">
                        <span className="font-body text-sm font-semibold text-on-surface">{r.label}</span>
                        <span className="min-w-0 font-label text-xs text-[#556274]">
                          {formatRupees(r.received_paise)} received · {formatRupees(r.paid_back_paise)} paid back · <b className="text-on-surface">{formatRupees(r.net_paise)} net</b>
                        </span>
                      </li>
                    ))}
                  </ul>
                </SectionCard>
              )}
            </div>
          );
        }}
      </ReportFrame>
    </div>
  );
}
