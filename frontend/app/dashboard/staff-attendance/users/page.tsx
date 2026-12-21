"use client";

import Link from "next/link";
import { useState } from "react";
import { useAct, useScreen } from "../context";
import { busyLabel, useAsk } from "../forms";
import { Badge, Card, NotYet } from "../parts";
import { AddLogin } from "./AddLogin";
import { EditLogin } from "./EditLogin";
import type { Login, LoginsData } from "./types";

export default function LoginsPage() {
  const { data, error, reload } = useScreen<LoginsData>("users");
  const { act, busy } = useAct(reload);
  const [open, setOpen] = useState<number | "new" | null>(null);
  const { ask, modal } = useAsk(busy !== null);

  if (!data) return <NotYet error={error} onRetry={() => void reload()} />;

  const close = () => setOpen(null);
  const setActive = async (u: Login, on: boolean) => {
    await act("user-active", { id: u.id, on }, { key: `active-${u.id}`, done: `${u.name} is switched ${on ? "on" : "off"}.` });
  };
  const switchOff = (u: Login) => ask({
    title: `Switch off ${u.name}?`,
    description: "They can no longer open Staff Attendance or use its menu on WhatsApp. "
      + "Their Anril login stays. You can switch them on again.",
    confirm: "Switch off",
    tone: "danger",
    wait: true,
    run: () => setActive(u, false),
  });

  return (
    <div className="space-y-4">
      <Card
        title="Who may see and approve"
        right={open === "new" ? null : (
          <button type="button" className="btn-primary min-h-10" onClick={() => setOpen("new")}>Add a person</button>
        )}
      >
        <ul className="space-y-1 text-sm text-ink-secondary">
          <li><b className="text-ink">Owner</b>: everything.</li>
          <li><b className="text-ink">HR</b>: all staff, leave, holidays, review, salary and Excel. Not settings, offices or logins.</li>
          <li><b className="text-ink">Branch manager</b>: only the people of their own office. No salaries.</li>
        </ul>
        <p className="mt-3 text-sm text-ink-muted">
          New Anril logins are made on
          the <Link href="/dashboard/roles" className="font-semibold text-primary underline">Roles &amp; access</Link> page.
          Here you choose who of them may use Staff Attendance.
        </p>
        {open === "new" ? <AddLogin data={data} act={act} busy={busy} onClose={close} /> : null}
      </Card>

      <Card
        title={`People (${data.users.length})`}
        note={"They approve from their WhatsApp number, so a request shows “Approved by Priya (HR)”. "
          + "Nobody can approve or add their own leave and requests: that is what the staff record is for."}
      >
        <ul className="divide-y divide-border-subtle">
          {data.users.map((u) => (
            <li key={u.id} className="py-3 first:pt-0 last:pb-0">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <Person u={u} />
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    className="btn-secondary min-h-10"
                    aria-expanded={open === u.id}
                    aria-label={`Edit ${u.name}`}
                    onClick={() => setOpen(open === u.id ? null : u.id)}
                  >
                    Edit
                  </button>
                  {u.can_switch ? (
                    <button
                      type="button"
                      className="btn-ghost min-h-10"
                      disabled={busy !== null}
                      aria-label={`Switch ${u.active ? "off" : "on"} ${u.name}`}
                      onClick={() => (u.active ? switchOff(u) : void setActive(u, true))}
                    >
                      {busyLabel(busy, `active-${u.id}`, u.active ? "Switch off" : "Switch on", "Saving…")}
                    </button>
                  ) : null}
                </div>
              </div>
              {open === u.id ? <EditLogin u={u} data={data} act={act} busy={busy} onClose={close} /> : null}
            </li>
          ))}
        </ul>
      </Card>

      {modal}
    </div>
  );
}

function Person({ u }: { u: Login }) {
  return (
    <div className="min-w-0 text-sm">
      <p className="flex flex-wrap items-center gap-2">
        <b className="text-ink">{u.name}</b>
        <span className="text-ink-secondary">
          {u.role_name} · {u.office === "?" ? "no office yet" : u.office === "All" ? "All offices" : u.office}
        </span>
        {u.you ? <Badge kind="good">You</Badge> : null}
        {u.active ? null : <Badge kind="off">Switched off</Badge>}
      </p>
      <p className="mt-1 text-ink-muted">
        {u.phone_text ? `WhatsApp ${u.phone_text}` : "No WhatsApp number"} · {u.signs_in ? "Signs in to Anril" : "WhatsApp only"}
      </p>
      <p className="mt-0.5 text-ink-muted">
        {u.own_staff ? `Staff record: ${u.own_staff}${u.by_number ? " (same number)" : ""}` : "Not on staff"}
      </p>
    </div>
  );
}
