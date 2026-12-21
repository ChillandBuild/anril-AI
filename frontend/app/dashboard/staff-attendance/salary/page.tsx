"use client";

import { Suspense } from "react";
import { toast } from "sonner";
import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { useAttendance, useAct, useDownload, useScreen } from "../context";
import { PickPeriod, TeamSelect, useFilters } from "../filters";
import { busyLabel, useAsk } from "../forms";
import { Badge, Card, Empty, NotYet, Table } from "../parts";
import { FinalMonths, monthQuestion, type FinalMonth } from "./FinalMonths";

/** views.salary */
interface SalaryData {
  month: string;
  month_name: string;
  max_month: string;
  team: string;
  teams: string[];
  title: string;
  note: string;
  columns: string[];
  rows: { name: string; where: string; cells: string[]; not_paid: string }[];
  total: { label: string; cells: string[] } | null;
  final: { when: string; by: string } | null;
  can_final: boolean;
  can_reopen: boolean;
  estimate: boolean;
  phone: string;
  finalised: FinalMonth[];
  last_month: string;
}

export default function SalaryPage() {
  return (
    <Suspense fallback={<NotYet error={null} onRetry={() => undefined} />}>
      <Salary />
    </Suspense>
  );
}

function Salary() {
  const { office } = useAttendance();
  const { get, set } = useFilters();
  const month = get("month");
  const team = get("team");
  const { data, error, reload } = useScreen<SalaryData>("salary", { month, team });
  const { act, busy } = useAct(reload);
  const { download, busy: downloading } = useDownload();
  const { ask, modal } = useAsk();
  const paged = usePagedList(data?.rows ?? [], `${data?.month}|${data?.team}|${office}`);

  // While salary is switched off (Features) the server says so: that text is the whole page.
  if (!data || error) return <NotYet error={error} onRetry={() => void reload()} />;

  const setMonth = (form: { month: string; do: "final" | "reopen" }) =>
    act("salary-month", form, { done: form.do === "final" ? "Marked as final." : "Opened again.", key: `${form.do}-${form.month}` });
  const send = async () => {
    const done = await act<{ msg: string }>("salary-send", { month: data.month, team: data.team });
    if (done) toast.success(done.msg);
  };
  const notPaid = data.columns.findIndex((c) => c.startsWith("Not paid"));

  return (
    <div className="space-y-4">
      <Card>
        <div className="flex flex-wrap items-end gap-3">
          <PickPeriod type="month" label="Month" value={data.month} max={data.max_month} onPick={(m) => set({ month: m })} />
          <TeamSelect teams={data.teams} value={data.team} onChange={(t) => set({ team: t })} />
        </div>
      </Card>

      <Card
        title={`Salary · ${data.month_name}${data.team ? ` · ${data.team}` : ""}`}
        note={`${data.title} · Owner and HR only`}
        right={(
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn-secondary min-h-10" disabled={!data.phone || busy !== null} onClick={() => void send()}>
              {busyLabel(busy, "salary-send", "Send to my WhatsApp", "Sending…")}
            </button>
            <button type="button" className="btn-primary min-h-10" disabled={downloading}
              onClick={() => void download("excel", { type: "salary", month: data.month, team: data.team })}>
              {downloading ? "Making the file…" : "Download Excel"}
            </button>
          </div>
        )}
      >
        <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
          {data.final ? (
            <>
              <Badge kind="approved">Final</Badge>
              <span className="text-ink-muted">since {data.final.when} by {data.final.by}</span>
            </>
          ) : <Badge kind="pending">Not final</Badge>}
          {data.can_final ? (
            <button type="button" className="btn-primary min-h-10" disabled={busy !== null}
              onClick={() => ask(monthQuestion(data.month, data.month_name, setMonth, true))}>
              {busyLabel(busy, `final-${data.month}`, "Mark as final", "Saving…")}
            </button>
          ) : null}
          {data.can_reopen ? (
            <button type="button" className="btn-secondary min-h-10" disabled={busy !== null}
              onClick={() => ask(monthQuestion(data.month, data.month_name, setMonth, false))}>
              {busyLabel(busy, `reopen-${data.month}`, "Open again", "Saving…")}
            </button>
          ) : null}
          {data.estimate ? <span className="text-ink-muted">This month has not ended yet: the numbers are so far (an estimate).</span> : null}
        </div>

        {data.rows.length ? (
          <>
            <Table head={["Name", ...data.columns]} minWidth={980}>
              {paged.pageItems.map((r, i) => (
                <tr key={`${r.name}-${i}`}>
                  <td>
                    <span className="font-semibold text-ink">{r.name}</span>
                    {r.where ? <span className="block text-xs text-ink-muted">{r.where}</span> : null}
                  </td>
                  {r.cells.map((c, j) => (
                    <td key={j} className="whitespace-nowrap">
                      {c}
                      {j === notPaid ? <span className="block text-xs text-ink-muted">{r.not_paid}</span> : null}
                    </td>
                  ))}
                </tr>
              ))}
              {data.total ? (
                <tr className="font-bold text-ink">
                  <td>{data.total.label}</td>
                  {data.total.cells.map((c, j) => <td key={j} className="whitespace-nowrap">{c}</td>)}
                </tr>
              ) : null}
            </Table>
            <Pagination page={paged.page} total={paged.total} pageSize={paged.pageSize} onPageChange={paged.setPage} noun="people" />
          </>
        ) : <Empty>Nobody in this month.</Empty>}

        <p className="mt-3 text-sm text-ink-muted">
          How it is counted: {data.note}. A person with no monthly salary set shows –: set it on the Staff page. The same numbers as the
          Excel file. &quot;Send to my WhatsApp&quot; sends that file to{" "}
          {data.phone ? `this login's number ${data.phone}.`
            : "this login's WhatsApp number. None is set: the owner adds it on the Logins page."}
        </p>
      </Card>

      <FinalMonths months={data.finalised} lastMonth={data.last_month} busy={busy} ask={ask} setMonth={setMonth} />
      {modal}
    </div>
  );
}
