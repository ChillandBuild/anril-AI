"use client";

import { useEffect } from "react";
import { NO_SERVER, type ScreenNow } from "@/lib/attendancePublic";
import { ScreenStore, type ScreenState } from "./screenState";
import { useStore } from "./store";

/** Full-screen office QR + 6-digit code. In English, as the office screen always was: it belongs to no one person. */
export function OfficeScreen({ token }: { token: string }) {
  const [state] = useStore<ScreenState, ScreenStore>(() => new ScreenStore(token));
  return <ScreenView state={state} />;
}

/** The API's svg has a fixed size and no viewBox, so it would be cut off instead of growing with the screen. */
export const growing = (svg: string) => svg.replace(/^<svg width="(\d+)" height="(\d+)"/, '<svg viewBox="0 0 $1 $2"');

export function ScreenView({ state: { now, offline } }: { state: ScreenState }) {
  const office = now && now.state !== "old" ? now.office : "";
  useEffect(() => {
    document.title = office ? `Office QR · ${office}` : "Office QR";
  }, [office]);
  return (
    <main className="flex min-h-screen flex-col items-center justify-center bg-white px-4 text-center text-xl text-ink">
      {now && now.state !== "old" && <h1 className="m-2 text-3xl font-extrabold">{now.company} · {now.office}</h1>}
      {offline ? <><p>{NO_SERVER.en}</p><p lang="ta">{NO_SERVER.ta}</p></> : <Now now={now} />}
    </main>
  );
}

function Now({ now }: { now: ScreenNow | null }) {
  if (now?.state === "old") return <p>This office screen link is old. Open the new one from the Offices page.</p>;
  if (now?.state === "off") return <p>The office QR is turned off for this office (Offices page).</p>;
  const code = now?.code ?? "······";
  return (
    <>
      {now?.svg && <div className="w-[min(70vmin,560px)] [&>svg]:h-auto [&>svg]:w-full" dangerouslySetInnerHTML={{ __html: growing(now.svg) }} />}
      {now && !now.svg && <p>Set the attendance WhatsApp number in Settings to show the QR.</p>}
      <p className="my-2.5 font-mono text-[64px] font-bold leading-none tracking-[8px]">{code}</p>
      <p className="text-lg text-ink-secondary">
        Scan with your phone camera to check in or out on WhatsApp.<br />
        Or send <b>CODE {now?.code}</b> to the attendance number.
      </p>
      <p className="mt-2 text-lg text-ink-secondary">New code every 30 seconds · {now?.time}</p>
    </>
  );
}
