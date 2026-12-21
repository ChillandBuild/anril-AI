"use client";

import { useEffect, useRef, useState } from "react";
import type { DayCell, DayDetail, DayLine, DayMark, MonthGrid } from "@/lib/attendancePublic";
import { Muted } from "./ui";

type Texts = Record<string, string>;

const COLOUR: Record<NonNullable<DayCell["kind"]>, string> = {
  present: "bg-emerald-100 text-emerald-900", offwork: "bg-emerald-100 text-emerald-900", late: "bg-amber-100 text-amber-900",
  absent: "bg-rose-100 text-rose-900", leave: "bg-sky-100 text-sky-900", off: "bg-slate-200 text-slate-700",
  holiday: "bg-fuchsia-100 text-fuchsia-900", notyet: "",
};
const PLAIN = "border border-border bg-white text-ink-muted";
const FLAG = "ring-2 ring-inset ring-danger";

const TONE: Record<DayLine["tone"], string> = {
  good: "text-emerald-800", warn: "text-amber-800", bad: "text-rose-800", leave: "text-sky-800", holiday: "text-fuchsia-800", "": "",
};

/** show(month, day): another month ("", month) or one day of this one. */
export function MonthCalendar({ grid, picked, texts, busy, show }: {
  grid: MonthGrid;
  picked: string | null;
  texts: Texts;
  busy: boolean;
  show: (month: string, day: string) => void;
}) {
  const turn = "min-h-[44px] rounded-xl bg-secondary-bg px-4 text-sm font-bold text-ink disabled:opacity-40";
  return (
    <div aria-busy={busy}>
      <h2 className="text-lg font-extrabold">{grid.title}</h2>
      <div className="mt-2 flex gap-2">
        <button type="button" onClick={() => show(grid.prev, "")} disabled={busy} className={turn}>{texts["cal.prev"]}</button>
        {grid.next && <button type="button" onClick={() => show(grid.next ?? "", "")} disabled={busy} className={turn}>{texts["cal.next"]}</button>}
      </div>
      <div className="my-3 flex flex-wrap gap-x-3 gap-y-1 text-xs font-bold">
        {grid.legend.map(({ kind, label }) => (
          <span key={kind} className="inline-flex items-center gap-1">
            <i className={`h-3.5 w-3.5 rounded ${kind === "flag" ? FLAG : COLOUR[kind]}`} />{label}
          </span>
        ))}
      </div>
      <div className="grid grid-cols-7 gap-1.5">
        {grid.weekdays.map((name) => <span key={name} className="text-center text-xs font-bold text-ink-secondary">{name}</span>)}
        {grid.cells.map((cell, i) => (
          <button
            key={cell.day}
            type="button"
            onClick={() => show("", cell.day)}
            title={cell.title}
            aria-label={cell.title ? `${cell.n}, ${cell.title}` : String(cell.n)}
            aria-pressed={cell.day === picked}
            style={i === 0 ? { gridColumnStart: grid.lead + 1 } : undefined}
            className={`flex min-h-[52px] flex-col items-center justify-center rounded-lg ${(cell.kind && COLOUR[cell.kind]) || PLAIN} ${cell.flag ? FLAG : ""} ${cell.day === picked ? "outline outline-[3px] outline-offset-1 outline-primary" : ""}`}
          >
            <span className="text-[15px] font-extrabold leading-tight">{cell.n}</span>
            <span className="text-[11px] font-bold leading-tight">{cell.code}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

export function Lines({ lines }: { lines: DayLine[] }) {
  return (
    <dl className="divide-y divide-border">
      {lines.map((line, i) => (
        <div key={i} className="flex justify-between gap-3 py-2">
          <dt className="font-semibold">{line.label}</dt>
          <dd className={`text-right font-extrabold ${TONE[line.tone]}`}>{line.value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function DayDetails({ detail, texts, selfie }: { detail: DayDetail; texts: Texts; selfie: (id: number) => Promise<Blob | null> }) {
  const heading = useRef<HTMLHeadingElement>(null);
  // the picked day opens below the calendar: bring it into view on a small screen. Braces: new browsers return a promise.
  useEffect(() => {
    heading.current?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
  }, [detail.title]);
  const parts = [["day.breaks", detail.breaks], ["day.sc", detail.checks], ["day.req", detail.requests]] as const;
  return (
    <>
      <h2 ref={heading} className="scroll-my-24 text-lg font-extrabold">{detail.title}</h2>
      <Lines lines={detail.lines} />
      {detail.marks.length > 0 && (
        <>
          <h3 className="mb-1 mt-4 font-extrabold">{texts["day.marks"]}</h3>
          <ul className="divide-y divide-border">
            {detail.marks.map((mark) => <Mark key={mark.id} mark={mark} texts={texts} selfie={selfie} />)}
          </ul>
        </>
      )}
      {parts.map(([title, lines]) => lines.length > 0 && (
        <div key={title}>
          <h3 className="mb-1 mt-4 font-extrabold">{texts[title]}</h3>
          <Lines lines={lines} />
        </div>
      ))}
      {detail.note && <Muted>{detail.note}</Muted>}
    </>
  );
}

function Mark({ mark, texts, selfie }: { mark: DayMark; texts: Texts; selfie: (id: number) => Promise<Blob | null> }) {
  return (
    <li className="py-3">
      <div className="flex items-start justify-between gap-3">
        <p><b>{mark.title}</b>{mark.review_text && <Review state={mark.review} text={mark.review_text} />}</p>
        <p className="shrink-0 text-right font-extrabold">{mark.status}</p>
      </div>
      {(mark.map || mark.where) && (
        <Muted>
          {mark.map && <a href={mark.map} target="_blank" rel="noopener noreferrer" className="font-bold text-primary underline">{texts["day.map"]}</a>}
          {mark.map && mark.where && " · "}{mark.where}
        </Muted>
      )}
      {mark.checks && <Muted>{mark.checks}</Muted>}
      {mark.flags && <Muted>{texts["day.flags"]}: {mark.flags}</Muted>}
      {mark.selfie && <Selfie id={mark.id} name={texts["day.selfie"]} load={selfie} />}
    </li>
  );
}

const REVIEW: Record<string, string> = { needs_review: "bg-amber-100 text-amber-900", rejected: "bg-rose-100 text-rose-900" };

const Review = ({ state, text }: { state: string; text: string }) => (
  <span className={`ml-2 inline-block rounded-full px-2.5 py-0.5 text-xs font-bold ${REVIEW[state] ?? "bg-emerald-100 text-emerald-900"}`}>{text}</span>
);

/** The photo needs the session in a header, so it is fetched and shown from this phone's memory. A tap makes it bigger. */
function Selfie({ id, name, load }: { id: number; name: string; load: (id: number) => Promise<Blob | null> }) {
  const [url, setUrl] = useState("");
  const [big, setBig] = useState(false);
  const loader = useRef(load);
  loader.current = load;
  useEffect(() => {
    let made = "";
    let gone = false;
    void loader.current(id).then((photo) => {
      if (!photo || gone) return;
      made = URL.createObjectURL(photo);
      setUrl(made);
    });
    return () => {
      gone = true;
      if (made) URL.revokeObjectURL(made);
    };
  }, [id]);
  if (!url) return null;
  return (
    <button type="button" onClick={() => setBig(!big)} aria-expanded={big} className="mt-2 block">
      {/* eslint-disable-next-line @next/next/no-img-element -- a blob from our own API */}
      <img src={url} alt={name} className={`rounded-lg border border-border ${big ? "w-full" : "h-14 w-14 object-cover"}`} />
    </button>
  );
}
