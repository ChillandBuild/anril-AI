"use client";

import { useState } from "react";
import { Download } from "lucide-react";
import type { Query } from "@/lib/staffAttendance";
import { useDownload } from "../context";
import { Card } from "../parts";
import type { ReportsData } from "./page";

/** The Excel files, for the dates, office and team picked above. */
export function Downloads({ data }: { data: ReportsData }) {
  const { download, busy } = useDownload();
  const [making, setMaking] = useState("");
  const files = [...data.files, ...(data.salary_month ? [{ value: "salary", label: `Salary ${data.salary_month}` }] : [])];
  if (!files.length) return null;

  const get = (type: string) => {
    const days: Query = type === "salary" ? { month: data.salary_month } : { from: data.from, to: data.to };
    setMaking(type);
    void download("excel", { type, ...days, team: data.team, office: data.branch });
  };
  return (
    <Card title="Downloads" note="Excel files (.xlsx) for the dates, office and team picked above. Up to 62 days at a time.">
      <div className="flex flex-wrap gap-2">
        {files.map((f) => (
          <button key={f.value} type="button" className="btn-secondary min-h-10" disabled={busy} onClick={() => get(f.value)}>
            <Download size={16} aria-hidden /> {busy && making === f.value ? "Making the file" : f.label}
          </button>
        ))}
      </div>
    </Card>
  );
}
