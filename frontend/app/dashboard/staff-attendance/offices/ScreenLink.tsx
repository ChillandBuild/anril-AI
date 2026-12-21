"use client";

import { toast } from "sonner";
import { busyLabel } from "../forms";
import type { CardProps } from "./OfficeCard";

/** The private link the office screen opens to show the rotating QR. Anyone with it can see the code. */
export function ScreenLink({ office, busy, act, ask }: Omit<CardProps, "radius" | "myNet">) {
  const url = office.screen_url ?? "";
  const key = `screen-${office.id}`;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(url);
      toast.success("Link copied.");
    } catch {
      toast.error("Could not copy. Press and hold the link to copy it.");
    }
  };
  return (
    <div className="space-y-2">
      <p className="break-all rounded-lg bg-surface-mid px-3 py-2 font-mono text-xs text-ink">{url}</p>
      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn-secondary min-h-10" aria-label={`Copy the screen link of ${office.name}`}
          onClick={() => void copy()}>
          Copy link
        </button>
        <a href={url} target="_blank" rel="noopener noreferrer" className="btn-secondary inline-flex min-h-10 items-center"
          aria-label={`Open the screen of ${office.name} (new tab)`}>
          Open on the office screen
        </a>
        <button type="button" className="btn-ghost min-h-10" disabled={busy !== null} aria-label={`New screen link for ${office.name}`}
          onClick={() => ask({
            title: "Make a new screen link?", confirm: "Make a new link",
            description: "The old link stops working at once. Open the new link on the office screen afterwards.",
            run: () => act("office-screen", { id: office.id }, { key, done: "New link made. Open it on the office screen." }),
          })}>
          {busyLabel(busy, key, "New link", "Making…")}
        </button>
      </div>
    </div>
  );
}
