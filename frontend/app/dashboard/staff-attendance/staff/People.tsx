"use client";

import { useState } from "react";
import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { Select } from "@/components/ui/Select";
import { Badge, Card, Empty, Table } from "../parts";
import { AskDialog, busyLabel, RowButton } from "../forms";
import { PersonDialog } from "./PersonDialog";
import type { Changes } from "../context";
import type { Person, StaffScreen } from "./types";

type Open = { what: "add" } | { what: "edit" | "team" | "remove" | "add_back"; person: Person };

const digits = (text: string) => text.replace(/\D/g, "");

function find(people: Person[], typed: string): Person[] {
  const words = typed.trim().toLowerCase();
  if (!words) return people;
  const number = digits(words);
  return people.filter((p) => `${p.name} ${p.office} ${p.team} ${p.shift}`.toLowerCase().includes(words)
    || (number.length > 2 && !/[a-z]/.test(words) && p.phone.includes(number)));
}

/** The staff list with everything that can be done to one person. */
export function People({ data, act, busy, onTeam, onWelcome, onRefused }: Changes & {
  data: StaffScreen; onTeam: (team: string) => void; onWelcome: (name: string, went: "sent" | "failed") => void; onRefused: () => void;
}) {
  const [typed, setTyped] = useState("");
  const [open, setOpen] = useState<Open | null>(null);
  const close = () => setOpen(null);
  const { page, setPage, pageItems, total } = usePagedList(find(data.people, typed), `${typed}|${data.team}`);

  const change = async (name: string, person: Person, form: Record<string, string | boolean>, done: string) => {
    if (await act(name, { id: person.id, ...form }, { key: `${name}:${person.id}`, done })) close();
  };
  const welcome = async (person: Person) => {
    if (await act("staff-welcome", { id: person.id }, { key: `staff-welcome:${person.id}` })) onWelcome(person.name, "sent");
    else onRefused(); // the list then says it was not sent
  };

  return (
    <Card title="Staff" note={`${data.people.filter((p) => p.active).length} working${data.team ? ` in ${data.team}` : ""}`}
      right={data.can_add ? (
        <button type="button" className="btn-primary min-h-10" onClick={() => setOpen({ what: "add" })}>Add a person</button>
      ) : null}>
      <div className="mb-3 flex flex-wrap gap-2">
        <input type="search" aria-label="Search staff" placeholder="Search name, number, office, shift" className="input min-h-10 sm:!w-72"
          value={typed} onChange={(e) => setTyped(e.target.value)} />
        {data.teams.length || data.team ? (
          <Select aria-label="Team" className="sm:w-48" value={data.team} onChange={onTeam} placeholder={data.team || "All teams"}
            options={[{ value: "", label: "All teams" }, ...data.teams.map((t) => ({ value: t, label: t }))]} />
        ) : null}
      </div>
      {total ? (
        <Table minWidth={1040} head={["Name", "WhatsApp and consent", "Office", "Team", "Shift", "Weekly off", "Joined / left",
          ...(data.shows_salary ? ["Monthly salary"] : []), <span key="act" className="sr-only">Actions</span>]}>
          {pageItems.map((p) => (
            <Row key={p.id} p={p} salary={data.shows_salary} busy={busy} onOpen={setOpen} onWelcome={() => void welcome(p)}
              onKeep={() => void change("staff-active", p, { on: true }, `${p.name} stays.`)} />
          ))}
        </Table>
      ) : <Empty>{typed ? "Nobody found." : data.team ? "Nobody in this team." : "No staff yet."}</Empty>}
      <Pagination page={page} total={total} onPageChange={setPage} noun="people" />

      {open?.what === "add" || open?.what === "edit" ? (
        <PersonDialog data={data} person={open.what === "edit" ? open.person : undefined} act={act} busy={busy} onClose={close}
          onSaved={(name, went) => {
            close();
            if (went) onWelcome(name, went);
          }} />
      ) : null}
      {open?.what === "team" ? (
        <AskDialog title={`Team of ${open.person.name}`} submit="Save" busy={busy !== null} initial={open.person.team} onClose={close}
          field={{ label: "Team", maxLength: 40, suggestions: data.teams, hint: "Empty = no team." }}
          onSave={(team) => void change("staff-team", open.person, { team }, "Team saved.")} />
      ) : null}
      {open?.what === "remove" ? (
        <AskDialog title={`Remove ${open.person.name}?`} submit="Remove" danger busy={busy !== null} initial={data.today} onClose={close}
          note="They can check in up to their last working day. After it Anril treats them as an unknown number. Their records and selfies stay."
          field={{ label: "Last working day", type: "date", required: true }}
          onSave={(last_day) => void change("staff-active", open.person, { on: false, last_day },
            `${open.person.name}: last working day ${last_day}.`)} />
      ) : null}
      {open?.what === "add_back" ? (
        <AskDialog title={`Add back ${open.person.name}`} submit="Add back" busy={busy !== null} initial={data.today} onClose={close}
          note="Their earlier days stay. The time away does not count as absent."
          field={{ label: "Joins again on", type: "date", required: true }}
          onSave={(joined_on) => void change("staff-active", open.person, { on: true, joined_on }, `${open.person.name} is back.`)} />
      ) : null}
    </Card>
  );
}

function Row({ p, salary, busy, onOpen, onWelcome, onKeep }: {
  p: Person; salary: boolean; busy: string | null; onOpen: (open: Open) => void; onWelcome: () => void; onKeep: () => void;
}) {
  const button = (what: "edit" | "team" | "remove" | "add_back", text: string, label: string) => (
    <RowButton label={label} disabled={busy !== null} onClick={() => onOpen({ what, person: p })}>{text}</RowButton>
  );
  return (
    <tr className={p.active ? undefined : "text-ink-muted"}>
      <td>
        <span className="font-semibold">{p.name}</span> {p.active ? null : <Badge>Left</Badge>}
        <span className="block text-xs text-ink-muted">{p.level}{p.tamil ? " · தமிழ்" : ""}</span>
      </td>
      <td>
        <span className="mb-1 block whitespace-nowrap">{p.phone_text}</span>
        <Badge kind={p.consent.ok ? "good" : "wait"}>{p.consent.text}</Badge>
        {p.consent.when ? <span className="mt-0.5 block text-xs text-ink-muted">{p.consent.when}</span> : null}
        {p.can_welcome ? (
          <span className="mt-1 block">
            <RowButton label={`Send welcome to ${p.name}`} disabled={busy !== null} onClick={onWelcome}>
              {busyLabel(busy, `staff-welcome:${p.id}`, "Send welcome", "Sending…")}
            </RowButton>
          </span>
        ) : null}
      </td>
      <td>{p.office}</td>
      <td>{p.can_team ? button("team", p.team || "Set team", `Team of ${p.name}: ${p.team || "none"}`) : p.team}</td>
      <td>{p.shift}<span className="block whitespace-nowrap text-xs text-ink-muted">{p.shift_label}</span></td>
      <td>{p.weekly_off}</td>
      <td className="text-xs text-ink-muted">
        {p.joined_on ? <span className="block whitespace-nowrap">from {p.joined_on}</span> : null}
        {p.left_on ? <span className="block whitespace-nowrap">{p.can === "keep" ? "leaving after" : "last day"} {p.left_on}</span> : null}
      </td>
      {salary ? <td>{p.salary_text || "–"}</td> : null}
      <td>
        {p.can ? (
          <div className="flex gap-1.5">
            {p.can === "add_back" ? button("add_back", "Add back", `Add back ${p.name}`) : button("edit", "Edit", `Edit ${p.name}`)}
            {p.can === "remove" ? button("remove", "Remove", `Remove ${p.name}`) : null}
            {p.can === "keep" ? <RowButton label={`Keep ${p.name}`} disabled={busy !== null} onClick={onKeep}>Keep</RowButton> : null}
          </div>
        ) : null}
      </td>
    </tr>
  );
}
