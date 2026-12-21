"use client";

import { useEffect, type ReactNode } from "react";
import { LOST, NO_SERVER, TRY_AGAIN, type Lang } from "@/lib/attendancePublic";

// The look shared by the staff's pages: one narrow column for a phone, big buttons, only the project's own colours.

const button =
  "min-h-[52px] w-full rounded-xl px-4 py-3 text-base font-bold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-40";
export const mainButton = `${button} bg-primary text-white`;
export const lightButton = `${button} bg-secondary-bg text-ink`;

export function Shell({ lang, title, children }: { lang?: Lang; title?: string; children: ReactNode }) {
  useEffect(() => {
    if (title) document.title = title;
    if (lang) document.documentElement.lang = lang;
  }, [lang, title]);
  return (
    <main lang={lang} className="min-h-screen bg-slate-50 px-4 pb-10 pt-4 text-base text-ink">
      <div className="mx-auto w-full max-w-[480px] space-y-3">{children}</div>
    </main>
  );
}

export function Box({ id, title, children }: { id?: string; title?: string; children: ReactNode }) {
  return (
    <section id={id} className="rounded-2xl border border-border bg-white p-4">
      {title && <h2 className="mb-3 text-lg font-extrabold">{title}</h2>}
      {children}
    </section>
  );
}

export const Muted = ({ children }: { children: ReactNode }) => <p className="text-sm text-ink-secondary">{children}</p>;

/** Sentences that change by themselves; read out by screen readers. */
export const Live = ({ children }: { children: ReactNode }) => (
  <p role="status" className="whitespace-pre-line text-sm text-ink-secondary">{children}</p>
);

export const Loading = () => (
  <Shell>
    <div role="status" aria-label="Loading" className="flex justify-center py-24">
      <span className="h-8 w-8 animate-spin rounded-full border-4 border-border border-t-primary" />
    </div>
  </Shell>
);

/** The page could not be loaded. sentence: the API's words if it gave any; else ours, in both languages. */
export function Failed({ sentence, onRetry }: { sentence: string; onRetry: () => void }) {
  return (
    <Shell>
      <Box>
        <div role="alert" className="space-y-2 py-4 text-center">
          {sentence ? <p>{sentence}</p> : <><p>{NO_SERVER.en}</p><p lang="ta">{NO_SERVER.ta}</p></>}
        </div>
        <button type="button" onClick={onRetry} className={mainButton}>
          {TRY_AGAIN.en} · <span lang="ta">{TRY_AGAIN.ta}</span>
        </button>
      </Box>
    </Shell>
  );
}

/** A used or old link, a paused company, leave switched off. */
export function Closed({ page }: { page: { state: string; lang: Lang; title: string; text: string } }) {
  return (
    <Shell lang={page.lang} title={page.title}>
      <Box>
        {page.state === "paused" && <p className="text-center text-4xl">⏸</p>}
        <h1 className="text-xl font-extrabold">{page.title}</h1>
        <p className="mt-2 whitespace-pre-line">{page.text}</p>
      </Box>
    </Shell>
  );
}

/** The last thing a sent page shows. */
export function Finished({ lang, title, icon, message, close }: { lang: Lang; title: string; icon: string; message: string; close: string }) {
  return (
    <Shell lang={lang} title={title}>
      <Box>
        <div role="status">
          <p className="text-center text-4xl">{icon}</p>
          <h1 className="mt-2 whitespace-pre-line text-xl font-extrabold">{message}</h1>
        </div>
        <div className="mt-2"><Muted>{close}</Muted></div>
      </Box>
    </Shell>
  );
}

/** The answer to a send never came, and the link is used now. */
export const Lost = ({ lang, title }: { lang: Lang; title: string }) => (
  <Finished lang={lang} title={title} icon="ℹ️" message={LOST[lang].title} close={LOST[lang].text} />
);
