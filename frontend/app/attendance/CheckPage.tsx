"use client";

import { useEffect, useRef } from "react";
import type { CheckPage as Page } from "@/lib/attendancePublic";
import { CheckStore, canSend, capture, type CheckState } from "./checkState";
import { useStore } from "./store";
import { Box, Closed, Failed, Finished, Live, Loading, Lost, Muted, Shell, lightButton, mainButton } from "./ui";

type Actions = Pick<CheckStore, "load" | "take" | "retake" | "locate" | "send">;

/** Check-in, check-out and the surprise check: the API says which one the link is for. */
export function CheckPage({ token }: { token: string }) {
  const [state, store] = useStore<CheckState, CheckStore>(() => new CheckStore(token));
  return <CheckView state={state} act={store} />;
}

export function CheckView({ state, act }: { state: CheckState; act: Actions }) {
  const { page, done } = state;
  if (state.failed !== null) return <Failed sentence={state.failed} onRetry={() => void act.load()} />;
  if (!page) return <Loading />;
  if (page.state !== "open") return <Closed page={page} />;
  if (state.lost) return <Lost lang={page.lang} title={page.title} />;
  const { texts } = page;
  if (done) return <Finished lang={page.lang} title={page.title} icon={done.ok ? "✅" : "⚠️"} message={done.message} close={texts.close} />;
  return (
    <Shell lang={page.lang} title={page.title}>
      <header>
        <h1 className="text-xl font-extrabold">{page.title} · {page.name}</h1>
        <Muted>{page.company}{texts.wifi}</Muted>
      </header>
      <Box>
        <ul className="space-y-2">
          {state.checks.map((line) => (
            <li key={line.id} className="flex gap-2">
              <span className="w-6 shrink-0">{line.icon}</span>
              <span>{line.text}</span>
            </li>
          ))}
        </ul>
        <div className="mt-2"><Muted>{texts.note}</Muted></div>
      </Box>
      {page.selfie && <Selfie state={state} texts={texts} act={act} />}
      <Box>
        <p role="status">{state.where}</p>
        {!state.locating && (
          <button type="button" onClick={() => act.locate()} disabled={state.sending} className={`mt-3 ${lightButton}`}>{texts.again}</button>
        )}
      </Box>
      <button type="button" onClick={() => void act.send()} disabled={!canSend(state)} className={mainButton}>{texts.send}</button>
      <Live>{state.message}</Live>
    </Shell>
  );
}

// Shown like a mirror; the photo itself is not turned.
const picture = "aspect-[3/4] w-full -scale-x-100 rounded-xl bg-navy object-cover";

function Selfie({ state: { camera, photo, sending }, texts, act }: { state: CheckState; texts: Page["texts"]; act: Actions }) {
  const video = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    const el = video.current;
    if (!el || !camera || photo) return;
    if (el.srcObject !== camera) el.srcObject = camera;
    el.play().catch(() => {}); // some phones pause it while it is hidden behind the photo
  }, [camera, photo]);
  return (
    <Box>
      <video ref={video} autoPlay playsInline muted className={photo ? "hidden" : picture} />
      {/* eslint-disable-next-line @next/next/no-img-element -- a photo made on this phone */}
      {photo && <img src={photo} alt="" className={picture} />}
      {photo ? (
        <button type="button" onClick={() => act.retake()} disabled={sending} className={`mt-3 ${lightButton}`}>{texts.retake}</button>
      ) : (
        <button type="button" onClick={() => video.current && act.take(capture(video.current))} disabled={!camera} className={`mt-3 ${mainButton}`}>
          {texts.take}
        </button>
      )}
    </Box>
  );
}
