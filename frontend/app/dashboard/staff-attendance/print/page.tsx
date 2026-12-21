"use client";

import Link from "next/link";
import { Suspense, useEffect } from "react";
import { Printer } from "lucide-react";
import { useScreen } from "../context";
import { NotYet } from "../parts";
import { WHAT_COUNTS } from "../numbers";
import { ROOT } from "../tabs";
import { useFilters } from "../filters";
import { PersonMonth, Summary, type Report } from "./Report";

/** On paper only the report: everything on the page that is not it, and does not hold it, is hidden (Anril's menu, header,
 * notices, pop-ups). What holds it loses its own layout, because a flex box does not break over pages. */
const PRINT_CSS = `@media print {
  @page { size: A4; margin: 12mm; }
  body :not(:has(#attendance-report), #attendance-report, #attendance-report *) { display: none !important; }
  body, body :has(#attendance-report) {
    display: block !important; margin: 0 !important; padding: 0 !important; min-height: 0 !important; overflow: visible !important; background: #fff !important;
  }
  #attendance-report * { print-color-adjust: exact; -webkit-print-color-adjust: exact; }
}`;

export default function PrintPage() {
  return <Suspense><Print /></Suspense>;
}

const lastDay = (month: string) => `${month}-${new Date(Date.UTC(Number(month.slice(0, 4)), Number(month.slice(5)), 0)).getUTCDate()}`;

function Print() {
  const { get } = useFilters();
  const [month, staff, branch, team, each] = ["month", "staff", "branch", "team", "each"].map(get);
  const { data, error, reload } = useScreen<Report>("person", { month, staff, branch, team, each });
  const title = data ? `${data.company} · Attendance ${data.month_name} · ${data.about}` : "";
  useEffect(() => {
    if (!title) return;
    const before = document.title;
    document.title = title; // the browser proposes it as the name of the PDF
    return () => {
      document.title = before;
    };
  }, [title]);
  if (!data || error) return <NotYet error={error} onRetry={reload} />;

  const address = (path: string, filters: Record<string, string>) =>
    `${ROOT}/${path}?${new URLSearchParams(Object.entries({ branch, team, ...filters }).filter(([, value]) => value))}`;
  return (
    <>
      <style>{PRINT_CSS}</style>
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className="btn-primary min-h-10" onClick={() => window.print()}><Printer size={16} aria-hidden /> Print / Save as PDF</button>
        <Link href={address("reports", { from: `${data.month}-01`, to: lastDay(data.month) })} className="btn-ghost min-h-10">Back to Reports</Link>
        {staff ? null : (
          <Link href={address("print", { month: data.month, each: each === "1" ? "" : "1" })} className="btn-ghost min-h-10">
            {each === "1" ? "Summary only" : "With a page per person"}
          </Link>
        )}
        <span className="text-sm text-ink-muted">In the print window pick &quot;Save as PDF&quot; to get a PDF.</span>
      </div>
      <article id="attendance-report" className="rounded-card bg-white p-4 text-ink shadow-card ring-1 ring-[#c4c7c7]/15 sm:p-6 print:rounded-none print:p-0 print:shadow-none print:ring-0">
        <div className="mb-4 flex flex-wrap items-start justify-between gap-4 border-b-2 border-ink pb-3">
          <div>
            <h1 className="font-display text-xl font-bold">{data.company}</h1>
            <p className="text-sm font-semibold text-ink-secondary">Monthly attendance report · {data.month_name}{data.so_far ? ` (${data.so_far})` : ""}</p>
            <p className="text-sm font-semibold text-ink-secondary">{data.about}</p>
          </div>
          <p className="text-xs text-ink-secondary">Made {data.made}</p>
        </div>
        {data.summary ? <Summary summary={data.summary} overtime={data.overtime} /> : null}
        {data.people.map((p) => <PersonMonth key={p.id} person={p} overtime={data.overtime} newPage={data.summary !== null} />)}
        <p className="mt-4 text-xs text-ink-secondary">{WHAT_COUNTS}</p>
      </article>
    </>
  );
}
