"use client";

import { useState } from "react";
import { toast } from "sonner";
import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { attendance } from "@/lib/staffAttendance";
import { textOf, useDownload } from "../context";
import { Badge, Card, Table } from "../parts";

interface Line {
  line: number;
  name: string;
  phone: string | null;
  office: string;
  team: string;
  shift: string;
  joined: string;
  off: string;
  salary: number | null;
  errors: string[];
  again: boolean;
}
interface Checked { people: Line[]; rows: unknown[][]; file: string }

const say = (e: unknown) => toast.error(textOf(e, "That did not work. Please try again."));
const count = (n: number) => `${n} ${n === 1 ? "person" : "people"}`;

/** Excel import: the file is checked first and every line shown, then one button adds the good ones. */
export function ImportCard({ ownOffice, salary, today, onAdded }: {
  ownOffice: boolean; salary: boolean; today: string; onAdded: (added: number, skipped: number) => void;
}) {
  const { download, busy: making } = useDownload();
  const [checked, setChecked] = useState<Checked | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    try {
      await work();
    } catch (e) {
      say(e);
    } finally {
      setBusy(false);
    }
  };
  const check = (file: File) => run(async () => setChecked(await attendance.upload<Checked>("staff", file)));
  const add = ({ rows, file }: Checked) => run(async () => {
    const { added, skipped } = await attendance.confirmImport(rows, file);
    setChecked(null);
    onAdded(added, skipped);
  });

  if (checked) {
    return (
      <Preview checked={checked} salary={salary} today={today} busy={busy} onAdd={() => void add(checked)} onClose={() => setChecked(null)} />
    );
  }
  return (
    <Card title="Import staff from Excel" note="You see every line and its problems before anything is saved.">
      <p className="mb-3 text-sm text-ink-secondary">
        Columns: <b>Name</b> and <b>Phone</b> (needed), then Branch, Team, Shift, Joined{salary ? ", Salary" : ""} and Weekly off (if you like).
        {ownOffice ? " Everyone goes to your own office." : ""} A 10-digit number is taken as Indian (+91). Shift: a shift name, or times like
        9:30-6:30. Owners can also send the file on WhatsApp (Hi, then Staff).
      </p>
      <div className="flex flex-wrap gap-2">
        <label className="btn-primary min-h-10 focus-within:ring-2 focus-within:ring-primary/40 focus-within:ring-offset-2">
          {busy ? "Checking…" : "Pick the file to check"}
          <input type="file" accept=".xlsx,.csv" className="sr-only" disabled={busy}
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = ""; // so the same file, corrected, can be picked again
              if (file) void check(file);
            }} />
        </label>
        <button type="button" className="btn-secondary min-h-10" disabled={making} onClick={() => void download("staff-template")}>
          {making ? "Making the file…" : "Download the template"}
        </button>
      </div>
    </Card>
  );
}

function Preview({ checked, salary, today, busy, onAdd, onClose }: {
  checked: Checked; salary: boolean; today: string; busy: boolean; onAdd: () => void; onClose: () => void;
}) {
  const bad = checked.people.filter((p) => p.errors.length);
  const good = checked.people.filter((p) => !p.errors.length);
  const { page, setPage, pageItems, total } = usePagedList([...bad, ...good], checked);
  return (
    <Card title={`Import staff: ${checked.file}`}
      note={<>
        {count(total)} in the file: <b>{good.length} ready to add</b>
        {bad.length ? `, ${bad.length} with problems (not added, shown first)` : ""}.
      </>}>
      <Table minWidth={960}
        head={["Line", "Result", "Name", "WhatsApp", "Office", "Team", "Shift", "Joined", "Weekly off", ...(salary ? ["Salary"] : [])]}>
        {pageItems.map((p) => (
          <tr key={p.line}>
            <td>{p.line}</td>
            <td className="min-w-52">
              {p.errors.length ? <><Badge kind="bad">Problem</Badge><span className="mt-1 block text-danger">{p.errors.join(" · ")}</span></>
                : <Badge kind="good">{p.again ? "Will be added back" : "Will be added"}</Badge>}
              {p.again && !p.errors.length ? (
                <span className="mt-1 block text-xs text-ink-muted">
                  Joins again {p.joined || today}. Earlier days stay; the time away is not absent.
                </span>
              ) : null}
            </td>
            <td className="font-semibold">{p.name}</td>
            <td>{p.phone ? `+${p.phone}` : ""}</td>
            <td>{p.office || "First office"}</td>
            <td>{p.team}</td>
            <td>{p.shift || "Default"}</td>
            <td className="whitespace-nowrap">{p.joined || "today"}</td>
            <td>{p.off}</td>
            {salary ? <td>{p.salary === null ? "" : `₹${p.salary}`}</td> : null}
          </tr>
        ))}
      </Table>
      <Pagination page={page} total={total} onPageChange={setPage} noun="lines" />
      <div className="mt-3 flex flex-wrap gap-2">
        {good.length ? (
          <button type="button" className="btn-primary min-h-10" disabled={busy} onClick={onAdd}>
            {busy ? "Adding…" : `Add ${count(good.length)}`}
          </button>
        ) : null}
        <button type="button" className="btn-ghost min-h-10" disabled={busy} onClick={onClose}>{good.length ? "Cancel" : "Back"}</button>
      </div>
    </Card>
  );
}
