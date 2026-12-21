"use client";

import { useState } from "react";
import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { useScreen } from "../context";
import { TextField } from "../forms";
import { Card, Empty, NotYet, Table } from "../parts";

interface Change {
  when: string;
  who: string;
  what: string;
  target: string;
  old: string;
  new: string;
}

export default function LogPage() {
  const { data, error, reload } = useScreen<{ rows: Change[] }>("log");
  const [search, setSearch] = useState("");
  const words = search.toLowerCase().split(/\s+/).filter(Boolean);
  const found = (data?.rows ?? []).filter((r) => {
    const text = [r.when, r.who, r.what, r.target, r.old, r.new].join(" ").toLowerCase();
    return words.every((word) => text.includes(word));
  });
  const { page, setPage, pageItems, total } = usePagedList(found, search);

  if (!data) return <NotYet error={error} onRetry={() => void reload()} />;

  return (
    <Card title="Change log" note="Who changed what, and when. The last 300, newest first. This list cannot be edited.">
      <TextField label="Search" box="mb-3 max-w-sm" type="search" value={search} onChange={setSearch}
        placeholder="A name, a setting, a date" />
      {total ? (
        <Table head={["When", "Who", "What changed", "About", "Old", "New"]} minWidth={860}>
          {pageItems.map((r, i) => (
            <tr key={`${page}-${i}`}>
              <td className="whitespace-nowrap text-ink-muted">{r.when}</td>
              <td className="font-semibold text-ink">{r.who}</td>
              <td>{r.what}</td>
              <td className="max-w-60 break-words">{r.target || "–"}</td>
              <td className="max-w-60 break-words text-ink-muted">{r.old || "–"}</td>
              <td className="max-w-60 break-words">{r.new || "–"}</td>
            </tr>
          ))}
        </Table>
      ) : (
        <Empty>{data.rows.length ? "Nothing found. Try another word." : "No changes yet."}</Empty>
      )}
      <Pagination page={page} total={total} onPageChange={setPage} noun="changes" />
    </Card>
  );
}
