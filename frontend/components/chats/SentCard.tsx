"use client";
import { useState } from "react";
import { CornerUpLeft, ExternalLink, List, ShoppingBag, ClipboardList } from "lucide-react";
import type { SentCard as SentCardData } from "@/lib/api";
import { cn } from "@/lib/utils";

/** The banner picture on top of a message Anril sent, shown like WhatsApp does. */
export function SentCardBanner({ card, onDark }: { card: SentCardData; onDark: boolean }) {
  if (!card.header_image) return null;
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={card.header_image}
      alt=""
      loading="lazy"
      className={cn("-mx-3.5 -mt-2 mb-2 block max-h-[220px] w-[calc(100%+1.75rem)] max-w-none rounded-t-2xl object-cover",
        onDark ? "bg-white/10" : "bg-slate-100")}
    />
  );
}

/** The buttons, list or link under a message Anril sent. Shown only: the inbox never taps them
 *  (a shop link carries the customer's own token). */
export function SentCardButtons({ card, onDark }: { card: SentCardData; onDark: boolean }) {
  const [open, setOpen] = useState(false);
  const rows: { icon: React.ReactNode; label: string }[] = [];
  if (card.kind === "buttons") (card.buttons || []).forEach((b) => rows.push({ icon: <CornerUpLeft size={13} />, label: b }));
  if (card.kind === "cta" && card.cta_label) rows.push({ icon: <ExternalLink size={13} />, label: card.cta_label });
  if (card.kind === "flow" && card.cta_label) rows.push({ icon: <ClipboardList size={13} />, label: card.cta_label });
  if ((card.kind === "list" || card.kind === "catalog") && card.list_button) {
    rows.push({ icon: card.kind === "catalog" ? <ShoppingBag size={13} /> : <List size={13} />, label: card.list_button });
  }
  if (!rows.length && !card.footer) return null;
  const options = card.rows || [];
  const line = onDark ? "border-white/20" : "border-[#e6ebf1]";
  const accent = onDark ? "text-white" : "text-primary";

  return (
    <div className="-mx-3.5 mt-1.5">
      {card.footer && <p className={cn("px-3.5 pb-1 text-[11px]", onDark ? "text-white/70" : "text-[#64748b]")}>{card.footer}</p>}
      {rows.map((r) => (
        <div key={r.label} className={cn("flex items-center justify-center gap-1.5 border-t px-3 py-2 text-[12.5px] font-semibold", line, accent)}>
          {r.icon}
          <span className="truncate">{r.label}</span>
        </div>
      ))}
      {options.length > 0 && (
        <div className={cn("border-t px-3.5 py-1.5", line)}>
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            className={cn("text-[11px] font-semibold underline-offset-2 hover:underline", onDark ? "text-white/80" : "text-[#64748b]")}
          >
            {open ? "Hide options" : `${options.length} option${options.length === 1 ? "" : "s"}`}
          </button>
          {open && (
            <ul className={cn("mt-1 space-y-0.5 text-[11.5px]", onDark ? "text-white/85" : "text-[#334155]")}>
              {options.map((o, i) => <li key={`${o}-${i}`} className="truncate">• {o}</li>)}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
