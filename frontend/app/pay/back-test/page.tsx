"use client";

import { useEffect, useState } from "react";

// Opened from a WhatsApp button as /pay/back-test?to=<business number, digits only>. Each button
// tries one way back to the chat; the log says whether the page was still showing a second later.
const WAYS: { key: string; label: string; go: (to: string) => void }[] = [
  { key: "A", label: "Close this page", go: () => window.close() },
  { key: "B", label: "whatsapp:// link", go: (to) => { window.location.href = `whatsapp://send?phone=${to}`; } },
  { key: "C", label: "Open WhatsApp where it was", go: () => {
    window.location.href = "intent:#Intent;action=android.intent.action.MAIN;category=android.intent.category.LAUNCHER;package=com.whatsapp;end";
  } },
  { key: "D", label: "Android chat link", go: (to) => {
    window.location.href = `intent://send?phone=${to}#Intent;scheme=whatsapp;package=com.whatsapp;S.browser_fallback_url=${encodeURIComponent(`https://wa.me/${to}`)};end`;
  } },
  { key: "E", label: "Go back", go: () => window.history.back() },
  { key: "F", label: "wa.me (as before)", go: (to) => { window.location.href = `https://wa.me/${to}`; } },
];

export default function BackTest() {
  const [to, setTo] = useState("");
  const [info, setInfo] = useState("");
  const [log, setLog] = useState<string[]>([]);

  useEffect(() => {
    setTo((new URLSearchParams(window.location.search).get("to") || "").replace(/\D/g, ""));
    setInfo(`${navigator.userAgent} | history ${window.history.length}`);
  }, []);

  function tryWay(key: string, go: (to: string) => void) {
    const at = Date.now();
    go(to);
    window.setTimeout(() => {
      setLog((l) => [`${key}: ${document.hidden ? "page left" : "page still here"} after ${Date.now() - at} ms`, ...l]);
    }, 1000);
  }

  return (
    <div className="space-y-3">
      <h1 className="text-lg font-bold">Which one lands in the chat at once?</h1>
      <p className="text-sm text-[#5C6B66]">Tap one, note what happened, come back with the link and try the next.</p>
      {WAYS.map((w) => (
        <button key={w.key} onClick={() => tryWay(w.key, w.go)}
          className="block h-12 w-full rounded-xl bg-[#0E5E52] text-[15px] font-bold text-white">
          {w.key}. {w.label}
        </button>
      ))}
      <ul className="text-sm">{log.map((l, i) => <li key={i}>{l}</li>)}</ul>
      <p className="break-all text-[11px] text-[#8A9792]">{info}</p>
    </div>
  );
}
