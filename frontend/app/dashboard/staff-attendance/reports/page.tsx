"use client";

import Link from "next/link";
import { Suspense, useEffect, useRef } from "react";
import { Printer } from "lucide-react";
import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { Select } from "@/components/ui/Select";
import { ALL_OFFICES } from "@/lib/staffAttendance";
import { formatDate } from "@/lib/utils";
import { useAttendance, useScreen } from "../context";
import { Badge, Card, days, Empty, Field, NotYet, Table } from "../parts";
import { ROOT } from "../tabs";
import { DateInput, TeamSelect, Updating, useFilters } from "../filters";
import { options, type Option } from "../forms";
import { Downloads } from "./Downloads";
import { columns, WHAT_COUNTS, type PersonTotals } from "../numbers";

export interface ReportsData {
  from: string;
  to: string;
  branch: number | null;
  team: string;
  overtime: boolean;
  offices: Option<number>[];
  teams: string[];
  people: PersonTotals[];
  late: { id: number; name: string; late: number; percent: number }[];
  weekly: { title: string; text: string | null } | null;
  files: Option<string>[];
  salary_month: string | null;
  print_month: string;
}

export default function ReportsPage() {
  return <Suspense><Reports /></Suspense>;
}

function Reports() {
  const { me, office } = useAttendance();
  const { get, set } = useFilters();
  const { data, error, loading, reload } = useScreen<ReportsData>("reports", {
    from: get("from"), to: get("to"), branch: get("branch"), team: get("team"),
  });
  const before = useRef(office);
  useEffect(() => {
    if (before.current === office) return;
    before.current = office;
    set({ branch: null }); // the office just picked at the top counts, not the one picked here earlier
  }, [office, set]);
  if (!data) return <NotYet error={error} onRetry={reload} />;

  return (
    <>
      <Card>
        <div className="flex flex-wrap items-end gap-3">
          <DateInput label="From" max={me.today} value={(loading && get("from")) || data.from} onPick={(from) => set({ from })} />
          <DateInput label="To" max={me.today} value={(loading && get("to")) || data.to} onPick={(to) => set({ to })} />
          {data.offices.length ? (
            <Field label="Office">
              <Select
                aria-label="Office of this report"
                className="w-44"
                value={(loading && get("branch")) || String(data.branch ?? ALL_OFFICES)}
                onChange={(branch) => set({ branch })}
                options={[{ value: ALL_OFFICES, label: "All offices" }, ...options(data.offices)]}
              />
            </Field>
          ) : null}
          <TeamSelect teams={data.teams} value={get("team")} onChange={(team) => set({ team })} />
          <Updating loading={loading} error={error} onRetry={reload} />
        </div>
        <p className="mt-2 text-xs text-ink-muted">Up to 62 days at a time.</p>
      </Card>
      <Totals data={data} />
      <div className="grid items-start gap-4 lg:grid-cols-2">
        <MostLate late={data.late} />
        {data.weekly ? (
          <Card title={`Weekly alert · ${data.weekly.title}`} note="Sent every Monday with the morning summary (Settings → Monday weekly alert).">
            {data.weekly.text
              ? <p className="whitespace-pre-wrap rounded-xl bg-amber-50 p-3 text-sm text-ink">{data.weekly.text}</p>
              : <Empty>Nothing for last week yet.</Empty>}
          </Card>
        ) : null}
      </div>
      <Downloads data={data} />
    </>
  );
}

function Totals({ data }: { data: ReportsData }) {
  const { page, setPage, pageItems, total } = usePagedList(data.people, `${data.from}|${data.to}|${data.branch}|${data.team}`);
  const shown = columns(data.overtime);
  const print = (extra: Record<string, string>) => `${ROOT}/print?${new URLSearchParams({ month: data.print_month, ...extra })}`;
  const everyone = { branch: String(data.branch ?? ALL_OFFICES), ...(data.team ? { team: data.team } : {}) };
  return (
    <Card
      title={`${formatDate(data.from)} to ${formatDate(data.to)}${data.team ? ` · ${data.team}` : ""}`}
      note="Totals per person, the same numbers as the Monthly summary download."
      right={
        <div className="flex flex-wrap gap-2">
          <Link href={print(everyone)} className="btn-secondary min-h-10"><Printer size={16} aria-hidden /> Print {data.print_month}</Link>
          <Link href={print({ ...everyone, each: "1" })} className="btn-ghost min-h-10">With a page per person</Link>
        </div>
      }
    >
      {total ? (
        <>
          <Table minWidth={1080} head={["Person", ...shown.map((c) => c.label), "Print"]}>
            {pageItems.map((p) => (
              <tr key={p.id}>
                <td>
                  <Link href={`${ROOT}/calendar?staff=${p.id}&month=${data.print_month}`} className="font-semibold text-primary underline-offset-2 hover:underline">{p.name}</Link>
                  {p.left ? <span className="text-ink-muted"> (left)</span> : null}
                  <span className="block text-xs text-ink-muted">{p.where}</span>
                </td>
                {shown.map((c) => (
                  <td key={c.key}>{p[c.key] && (c.key === "late" || c.key === "absent") ? <Badge kind={c.key}>{p[c.key]}</Badge> : p[c.key]}</td>
                ))}
                <td>
                  <Link href={print({ staff: String(p.id) })} aria-label={`Print the month of ${p.name}`} className="-my-2 inline-flex h-10 w-10 items-center justify-center rounded-xl text-primary hover:bg-surface-mid">
                    <Printer size={16} aria-hidden />
                  </Link>
                </td>
              </tr>
            ))}
          </Table>
          <Pagination page={page} total={total} onPageChange={setPage} noun="people" />
        </>
      ) : <Empty>Nobody in these days.</Empty>}
      <p className="mt-3 text-xs text-ink-muted">{WHAT_COUNTS}</p>
    </Card>
  );
}

function MostLate({ late }: { late: ReportsData["late"] }) {
  return (
    <Card title="Most often late">
      {late.length ? (
        <ol className="space-y-2">
          {late.map((p) => (
            <li key={p.id} className="flex items-center gap-3 text-sm">
              <span className="w-32 truncate font-semibold text-ink" title={p.name}>{p.name}</span>
              <span aria-hidden className="h-4 flex-1 overflow-hidden rounded bg-surface-mid"><span className="block h-full rounded bg-warning" style={{ width: `${p.percent}%` }} /></span>
              <b className="w-16 text-right">{days(p.late)}</b>
            </li>
          ))}
        </ol>
      ) : <Empty>Nobody was late in these days.</Empty>}
    </Card>
  );
}
