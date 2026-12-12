"use client";

import { useEffect, useRef, useState } from "react";
import { PHONE } from "./content";
import { ASSISTANT_GREETING, ASSISTANT_LABEL, forgetPass, getPass } from "./site-assistant";
import s from "./SiteAssistant.module.css";

type Widget = { init: (opts: Record<string, unknown>) => void; destroy: () => void };
const widget = () => (window as unknown as { AnrilCompanion?: Widget }).AnrilCompanion;

function loadWidget(): Promise<void> {
  if (widget()) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "/companion-widget.js";
    script.onload = () => resolve();
    script.onerror = () => {
      script.remove(); // so the next tap can try again
      reject(new Error("widget script failed to load"));
    };
    document.head.appendChild(script);
  });
}

function storage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

/**
 * The chat bubble on the public pages. Nothing loads and no pass is asked for until the first tap; from then on
 * the widget draws its own button in the same place, so this one steps aside.
 */
export function SiteAssistant() {
  const [state, setState] = useState<"idle" | "opening" | "open" | "failed">("idle");
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      widget()?.destroy(); // the widget lives on <body>, so it would follow the visitor into the app
    };
  }, []);

  function openFailed(status: number, retried: boolean) {
    widget()?.destroy();
    if (status === 401) forgetPass(storage());
    if (status === 401 && !retried) void open(true);
    else setState("failed");
  }

  async function open(retried = false) {
    setState("opening");
    try {
      const [pass] = await Promise.all([getPass(storage()), loadWidget()]);
      if (!mounted.current) return;
      widget()!.init({
        companionId: pass.companion_id, userId: pass.user_id, exp: pass.exp, signature: pass.signature,
        label: ASSISTANT_LABEL, greeting: ASSISTANT_GREETING, open: true,
        onOpenFailed: (status: number) => openFailed(status, retried),
      });
      setState("open");
    } catch {
      if (mounted.current) setState("failed");
    }
  }

  if (state === "open") return null;
  return (
    <div className={s.dock}>
      <div role="status">
        {state === "failed" && (
          <p className={s.failed}>
            The assistant is not available right now. <a href={PHONE.whatsapp} rel="noopener">Message us on WhatsApp</a>
          </p>
        )}
      </div>
      <button type="button" className={s.bubble} onClick={() => open()} disabled={state === "opening"} aria-label={ASSISTANT_LABEL}>
        <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
          <path d="M21 11.5a8.5 8.5 0 0 1-12.4 7.6L3 21l1.9-5.6A8.5 8.5 0 1 1 21 11.5z" />
        </svg>
      </button>
    </div>
  );
}
