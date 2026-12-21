"use client";

import type { FormEvent, ReactNode } from "react";
import type { LeaveSend } from "@/lib/attendancePublic";
import { LeaveStore, type LeaveState } from "./leaveState";
import { useStore } from "./store";
import { Box, Closed, Failed, Finished, Live, Loading, Lost, Muted, Shell, mainButton } from "./ui";

const field = "mt-1 block min-h-[48px] w-full rounded-xl border border-border bg-white px-3 py-2 text-base font-normal text-ink";

export function LeaveForm({ token }: { token: string }) {
  const [state, store] = useStore<LeaveState, LeaveStore>(() => new LeaveStore(token));
  return <LeaveView state={state} act={store} />;
}

export function LeaveView({ state, act }: { state: LeaveState; act: Pick<LeaveStore, "load" | "send"> }) {
  const { page, done } = state;
  if (state.failed !== null) return <Failed sentence={state.failed} onRetry={() => void act.load()} />;
  if (!page) return <Loading />;
  if (page.state !== "open") return <Closed page={page} />;
  if (state.lost) return <Lost lang={page.lang} title={page.title} />;
  const { texts } = page;
  if (done) return <Finished lang={page.lang} title={page.title} icon={done.ok ? "📝" : "⚠️"} message={done.message} close={texts.close} />;

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const value = (name: keyof LeaveSend) => String(form.get(name) ?? "");
    void act.send({ type: value("type"), from_day: value("from_day"), to_day: value("to_day"), half: value("half"), reason: value("reason") });
  };
  return (
    <Shell lang={page.lang} title={page.title}>
      <header>
        <h1 className="text-xl font-extrabold">{page.title} · {page.name}</h1>
        <Muted>{page.company}</Muted>
      </header>
      {page.balances.length > 0 && (
        <Box>
          <Muted>{texts.year}</Muted>
          {page.balances.map((line) => <p key={line}>{line}</p>)}
        </Box>
      )}
      <Box>
        <form onSubmit={submit} className="space-y-3">
          <Field label={texts.type}>
            <select name="type" className={field}>
              {page.types.map((type) => <option key={type}>{type}</option>)}
            </select>
          </Field>
          <Field label={texts.from}><input type="date" name="from_day" required min={page.earliest} defaultValue={page.today} className={field} /></Field>
          <Field label={texts.to}><input type="date" name="to_day" required min={page.earliest} defaultValue={page.today} className={field} /></Field>
          <Field label={texts.half}>
            <select name="half" className={field}>
              <option value="">{texts.full}</option>
              <option value="first">{texts.first}</option>
              <option value="second">{texts.second}</option>
            </select>
          </Field>
          <Field label={texts.reason}><input name="reason" maxLength={200} placeholder={texts.example} className={field} /></Field>
          <button type="submit" disabled={state.sending} className={mainButton}>{texts.send}</button>
          <Live>{state.message}</Live>
        </form>
      </Box>
    </Shell>
  );
}

const Field = ({ label, children }: { label: string; children: ReactNode }) => (
  <label className="block text-sm font-semibold">{label}{children}</label>
);
