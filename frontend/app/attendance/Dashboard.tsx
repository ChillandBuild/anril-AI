"use client";

import { useRouter } from "next/navigation";
import type { ReactNode } from "react";
import type { Home, LinkPage } from "@/lib/attendancePublic";
import { DayDetails, MonthCalendar } from "./DayViews";
import { DashboardStore, type DashboardState } from "./dashboardState";
import { useStore } from "./store";
import { Box, Closed, Failed, Live, Loading, Muted, Shell, lightButton, mainButton } from "./ui";

export type Actions = Pick<DashboardStore, "load" | "open" | "show" | "cancel" | "selfie" | "close"> & { apply: () => void };

/** "My attendance", opened from WhatsApp. */
export function Dashboard({ token }: { token: string }) {
  const [state, store] = useStore<DashboardState, DashboardStore>(() => new DashboardStore(token));
  const router = useRouter();
  const apply = async () => {
    const path = await store.apply();
    if (path) router.push(path);
  };
  const act: Actions = {
    load: () => store.load(), open: () => store.open(), show: (month, day) => store.show(month, day), close: () => store.close(),
    cancel: (what, id) => store.cancel(what, id), selfie: (id) => store.selfie(id), apply: () => void apply(),
  };
  return <DashboardView state={state} act={act} />;
}

export function DashboardView({ state, act }: { state: DashboardState; act: Actions }) {
  const { failed, home, link, message, busy } = state;
  if (failed !== null) return <Failed sentence={failed} onRetry={() => void act.load()} />;
  if (home) return <HomePage home={home} message={message} busy={busy} act={act} />;
  if (!link) return <Loading />;
  if (link.state !== "ready") return <Closed page={link} />;
  return <OpenButton link={link} message={message} busy={busy} onOpen={() => void act.open()} />;
}

function OpenButton({ link, message, busy, onOpen }: { link: LinkPage; message: string; busy: boolean; onOpen: () => void }) {
  return (
    <Shell lang={link.lang} title={link.title}>
      <Box>
        <h1 className="text-xl font-extrabold">{link.hello}</h1>
        <p className="mb-4 mt-2">{link.text}</p>
        <button type="button" onClick={onOpen} disabled={busy} className={mainButton}>{link.button}</button>
        <Live>{message}</Live>
      </Box>
    </Shell>
  );
}

function HomePage({ home, message, busy, act }: { home: Home; message: string; busy: boolean; act: Actions }) {
  const { texts, balance, calendar } = home;
  const parts = [["cal", "dash.cal"], ["leave", "dash.lv"], ["requests", "dash.rq"], ...(home.salary === null ? [] : [["salary", "dash.salary"]])];
  return (
    <Shell lang={home.lang} title={texts["dash.title"]}>
      <header>
        <h1 className="text-xl font-extrabold">{home.hello}</h1>
        <Muted>{home.note}</Muted>
      </header>
      <nav className="flex flex-wrap gap-2">
        {parts.map(([id, text]) => (
          <a key={id} href={`#${id}`} className="rounded-full border border-border bg-white px-3 py-2 text-sm font-bold text-primary">{texts[text]}</a>
        ))}
      </nav>
      {/* stays in view while the calendar or a list further down is used */}
      <div className="sticky top-2 z-10" role="status">
        {message && <p className="whitespace-pre-line rounded-xl bg-navy px-4 py-3 font-semibold text-white">{message}</p>}
      </div>
      <Box id="cal">
        <MonthCalendar grid={calendar} picked={home.day} texts={texts} busy={busy} show={(month, day) => void act.show(month, day)} />
      </Box>
      <Box>
        {home.detail ? <DayDetails detail={home.detail} texts={texts} selfie={act.selfie} /> : <Muted>{texts["day.pick"]}</Muted>}
      </Box>
      <Box title={`${texts["dash.bal"]} · ${balance.year}`}>
        <Balance home={home} />
        {balance.loss_of_pay && <div className="mt-2"><Muted>{balance.loss_of_pay}</Muted></div>}
        {home.can_apply && (
          <div className="mt-4 space-y-1">
            <button type="button" onClick={act.apply} disabled={busy} className={mainButton}>{texts["dash.apply"]}</button>
            <Muted>{texts["dash.applyP"]}</Muted>
          </div>
        )}
      </Box>
      <Box id="leave" title={texts["dash.lv"]}>
        <Items none={texts["dash.none"]}>
          {home.leaves.map((lv) => (
            <Item key={lv.id} title={lv.type} note={lv.dates} status={lv.status_text}>
              {lv.can_cancel && <Cancel label={texts["dash.cancel"]} busy={busy} onClick={() => void act.cancel("leave", lv.id)} />}
            </Item>
          ))}
        </Items>
      </Box>
      <Box id="requests" title={texts["dash.rq"]}>
        <Items none={texts["dash.none"]}>
          {home.requests.map((r) => (
            <Item key={r.id} title={r.what} note={r.reason} status={r.status_text}>
              {r.can_cancel && <Cancel label={texts["dash.cancel"]} busy={busy} onClick={() => void act.cancel("request", r.id)} />}
            </Item>
          ))}
        </Items>
      </Box>
      {home.salary !== null && <Box id="salary" title={texts["dash.salary"]}><p className="whitespace-pre-line">{home.salary}</p></Box>}
      <button type="button" onClick={() => act.close()} className={lightButton}>{texts["dash.logout"]}</button>
    </Shell>
  );
}

function Balance({ home: { balance, texts } }: { home: Home }) {
  if (balance.rows.length === 0) return <Muted>{texts["dash.none"]}</Muted>;
  return (
    <table className="w-full text-left text-sm">
      <thead className="bg-secondary-bg">
        <tr>{["dash.type", "dash.left", "dash.taken"].map((key) => <th key={key} className="px-3 py-2 font-bold">{texts[key]}</th>)}</tr>
      </thead>
      <tbody>
        {balance.rows.map((row) => (
          <tr key={row.type} className="border-t border-border">
            <td className="px-3 py-2">{row.type}</td>
            <td className="px-3 py-2">{row.left ?? "–"}</td>
            <td className="px-3 py-2">{row.taken}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const Items = ({ none, children }: { none: string; children: ReactNode[] }) =>
  children.length > 0 ? <ul className="divide-y divide-border">{children}</ul> : <Muted>{none}</Muted>;

function Item({ title, note, status, children }: { title: string; note: string; status: string; children: ReactNode }) {
  return (
    <li className="flex items-center justify-between gap-3 py-3">
      <div className="min-w-0">
        <p className="font-bold">{title}</p>
        {note && <Muted>{note}</Muted>}
      </div>
      <div className="shrink-0 text-right">
        <p className="text-sm font-semibold">{status}</p>
        {children}
      </div>
    </li>
  );
}

const Cancel = ({ label, busy, onClick }: { label: string; busy: boolean; onClick: () => void }) => (
  <button type="button" onClick={onClick} disabled={busy} className="mt-1 min-h-[44px] rounded-xl bg-secondary-bg px-4 text-sm font-bold text-ink disabled:opacity-40">
    {label}
  </button>
);
