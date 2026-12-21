import Link from "next/link";
import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { formatDate } from "@/lib/utils";
import { Badge, Card, Empty, Table } from "../parts";
import { ROOT } from "../tabs";
import type { PersonNow, TodayData } from "./types";

/** Everybody on this day, or only the flagged ones. */
export function PeopleNow({ data }: { data: TodayData }) {
  const { day, show, team, overtime, people } = data;
  const { page, setPage, pageItems, total } = usePagedList(people, `${day}|${show}|${team}`);
  return (
    <div id="people" className="scroll-mt-20">
      <Card title={`Live attendance · ${formatDate(day)}`}>
        {people.length ? (
          <>
            <Table
              minWidth={960}
              head={["Name", "Status", "In", "Out", "Hours", "Break", ...(overtime ? ["Overtime"] : []), "Shift", "Checks"]}
            >
              {pageItems.map((p) => <Row key={p.id} person={p} day={day} overtime={overtime} />)}
            </Table>
            <Pagination page={page} total={total} onPageChange={setPage} noun="people" />
          </>
        ) : <Empty>{show === "review" ? "Nobody is flagged on this day." : team ? "Nobody in this team on this day." : "No staff yet. Add them on the Staff & shifts page."}</Empty>}
        <p className="mt-3 text-xs text-ink-muted">
          Checks = the first check-in of the day: GPS distance from the office · office internet ✓ / ✗ / – (not checked) · selfie ✓ / – · office QR
          where it is on.
        </p>
      </Card>
    </div>
  );
}

function Row({ person: p, day, overtime }: { person: PersonNow; day: string; overtime: boolean }) {
  return (
    <tr>
      <td>
        <Link href={`${ROOT}/calendar?staff=${p.id}&day=${day}`} className="font-semibold text-ink underline-offset-2 hover:underline">{p.name}</Link>
        <span className="block text-xs text-ink-muted">{p.where}</span>
      </td>
      <td><Badge kind={p.kind}>{p.status}</Badge></td>
      <td className="whitespace-nowrap">{p.in || "–"}</td>
      <td className={p.out === "Forgot" ? "font-semibold text-danger" : "whitespace-nowrap"}>{p.out || "–"}</td>
      <td>
        {p.hours}
        {p.short ? <span className="block text-xs text-ink-muted"><Badge kind="late">Short hours</Badge> {p.short}</span> : null}
      </td>
      <td>
        {p.break}
        {p.long_break ? <span className="block"><Badge kind="late">{p.long_break}</Badge></span> : null}
      </td>
      {overtime ? <td>{p.overtime}</td> : null}
      <td className="text-ink-muted">{p.shift} {p.roster ? <Badge kind="leave">Roster</Badge> : null}</td>
      <td className="text-xs text-ink-muted">{p.checks || "–"}</td>
    </tr>
  );
}
