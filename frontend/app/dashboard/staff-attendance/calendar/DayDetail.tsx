import type { ReactNode } from "react";
import { cn } from "@/lib/utils";
import { Badge, Card, SelfieButton } from "../parts";
import type { DayDetail as Detail, DayMark, Line } from "./types";

const TONE: Record<Line["tone"], string> = {
  good: "text-success", warn: "text-amber-700", bad: "text-danger", leave: "text-blue-700", holiday: "text-violet-700", "": "text-ink",
};

export function DayDetail({ detail, who }: { detail: Detail | null; who: string }) {
  if (!detail) return <Card title="Day details"><p className="text-sm text-ink-muted">Tap a day to see its details.</p></Card>;
  return (
    <Card title={detail.title} note={who}>
      <div className="space-y-5">
        <Lines lines={detail.lines} />
        {detail.marks.length ? (
          <Part title="Check-ins and check-outs">
            <ul className="space-y-3">{detail.marks.map((m) => <Mark key={m.id} mark={m} who={who} />)}</ul>
          </Part>
        ) : null}
        <LinesPart title="Breaks" lines={detail.breaks} />
        <LinesPart title="Surprise checks" lines={detail.checks} />
        <LinesPart title="Requests" lines={detail.requests} />
        {detail.note ? <p className="text-sm text-ink-muted">{detail.note}</p> : null}
      </div>
    </Card>
  );
}

function Part({ title, children }: { title: string; children: ReactNode }) {
  return <div><h3 className="mb-2 text-sm font-bold text-ink">{title}</h3>{children}</div>;
}

function LinesPart({ title, lines }: { title: string; lines: Line[] }) {
  return lines.length ? <Part title={title}><Lines lines={lines} /></Part> : null;
}

function Lines({ lines }: { lines: Line[] }) {
  if (!lines.length) return null;
  return (
    <dl className="divide-y divide-border-subtle text-sm">
      {lines.map((line, i) => (
        <div key={i} className="flex justify-between gap-4 py-2">
          <dt className="text-ink-secondary">{line.label}</dt>
          <dd className={cn("text-right font-semibold", TONE[line.tone])}>{line.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function Mark({ mark: m, who }: { mark: DayMark; who: string }) {
  return (
    <li className="flex gap-3 rounded-xl border border-border p-3 text-sm">
      {m.selfie ? <SelfieButton id={m.id} what={`${who}, ${m.title}`} /> : null}
      <div className="min-w-0 space-y-1">
        <p className="font-semibold text-ink">{m.title} <span className="font-normal text-ink-secondary">{m.status}</span></p>
        {m.review_text ? <Badge kind={m.review}>{m.review_text}</Badge> : null}
        {m.map || m.where ? (
          <p className="text-xs text-ink-muted">
            {m.map ? <a href={m.map} target="_blank" rel="noopener noreferrer" aria-label={`Map: ${m.title}`} className="font-semibold text-primary underline">Map</a> : null} {m.where}
          </p>
        ) : null}
        {m.checks ? <p className="text-xs text-ink-muted">{m.checks}</p> : null}
        {m.flags ? <p className="text-xs text-ink-secondary">Why flagged: {m.flags}</p> : null}
      </div>
    </li>
  );
}
