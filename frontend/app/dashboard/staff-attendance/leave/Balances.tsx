"use client";

import { useState } from "react";
import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { Card, Empty, Table } from "../parts";
import type { LeaveScreen } from "./types";

export function Balances({ balances }: Pick<LeaveScreen, "balances">) {
  const [typed, setTyped] = useState("");
  const name = typed.trim().toLowerCase();
  const { page, setPage, pageItems, total } = usePagedList(balances.rows.filter((r) => r.name.toLowerCase().includes(name)), name);
  return (
    <Card title={`Leave balances ${balances.year}`} note="Leave beyond the balance is loss of pay, and shows in the salary as unpaid leave."
      right={<input type="search" aria-label="Search leave balances" placeholder="Search a name" className="input min-h-10 sm:!w-56"
        value={typed} onChange={(e) => setTyped(e.target.value)} />}>
      {total ? (
        <Table minWidth={320 + 110 * balances.types.length}
          head={["Person", ...balances.types.map((t) => `${t} left`), "Loss of pay this month (days)"]}>
          {pageItems.map((r) => (
            <tr key={r.id}>
              <td className="font-semibold">{r.name}</td>
              {r.left.map((left, i) => <td key={balances.types[i]}>{left ?? "–"}</td>)}
              <td>{r.unpaid}</td>
            </tr>
          ))}
        </Table>
      ) : <Empty>{name ? "Nobody found." : "No staff yet."}</Empty>}
      <Pagination page={page} total={total} onPageChange={setPage} noun="people" />
    </Card>
  );
}
