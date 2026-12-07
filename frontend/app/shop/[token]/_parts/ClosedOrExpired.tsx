"use client";

import { Clock3, Link2Off } from "lucide-react";

// Shown instead of the shop when any call answers 404 "This link has expired" or 410 "The shop is closed right now".

export function ClosedOrExpired({ kind }: { kind: "expired" | "closed" }) {
  const Icon = kind === "expired" ? Link2Off : Clock3;
  return (
    <div className="flex flex-1 flex-col items-center justify-center px-8 py-24 text-center">
      <span className="flex h-16 w-16 items-center justify-center rounded-full bg-[#E3F1EE] text-[#0E5E52]">
        <Icon size={28} strokeWidth={1.75} aria-hidden />
      </span>
      {kind === "expired" ? (
        <p className="mt-5 max-w-[17rem] text-[15px] font-semibold leading-snug text-[#13201C]">
          This link has expired. Go back to WhatsApp and tap View catalogue.
        </p>
      ) : (
        <p className="mt-5 max-w-[17rem] text-[15px] font-semibold leading-snug text-[#13201C]">The shop is closed right now.</p>
      )}
    </div>
  );
}
