import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { Badge, Card, Empty, Table } from "../parts";
import { Place } from "./Marks";
import type { TodayData } from "./types";

export function SurpriseChecks({ data }: { data: TodayData }) {
  const { page, setPage, pageItems, total } = usePagedList(data.surprise.list, data.day);
  return (
    <div id="surprise" className="scroll-mt-20">
      <Card title="Surprise checks">
        {total ? (
          <>
            <Table head={["Name", "Sent", "Result", "Answered", "Location", "Note"]}>
              {pageItems.map((c, i) => (
                <tr key={`${c.staff_id}-${i}`}>
                  <td><b>{c.name}</b><span className="block text-xs text-ink-muted">{c.office}</span></td>
                  <td className="whitespace-nowrap">{c.sent}</td>
                  <td><Badge kind={c.tone}>{c.result}</Badge></td>
                  <td className="whitespace-nowrap">{c.answered || "–"}</td>
                  <td><Place map={c.map} distance={c.distance} of={`${c.name}, surprise check ${c.sent}`} /></td>
                  <td className="text-ink-muted">{c.note}</td>
                </tr>
              ))}
            </Table>
            <Pagination page={page} total={total} onPageChange={setPage} noun="checks" />
          </>
        ) : <Empty>None sent yet on this day. Each person in the office gets one or more at a random time during their shift.</Empty>}
      </Card>
    </div>
  );
}
