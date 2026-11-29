"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { Loader2, Search, X } from "lucide-react";
import { api } from "@/lib/api";
import type { CatalogItem } from "@/lib/api";
import { catalogPhotoState, priceLabel } from "../carousel-rules";

/** "Pick from Catalogue" on a carousel card: search the active Catalogue items and use one's photo, name and price. */
export default function CataloguePicker({ onPick, onClose }: { onPick: (item: CatalogItem) => void; onClose: () => void }) {
  const [list, setList] = useState<CatalogItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const box = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    let live = true;
    api.catalog
      .listItems()
      .then((items) => { if (live) setList(items.filter((i) => i.status === "ready")); })
      .catch(() => { if (live) setError("Couldn't load your Catalogue. Please try again."); });
    input.current?.focus();
    return () => { live = false; };
  }, []);

  useEffect(() => {
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) onClose(); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [onClose]);

  const shown = useMemo(() => {
    const term = q.trim().toLowerCase();
    return (list ?? []).filter((i) => !term || i.name.toLowerCase().includes(term)).slice(0, 60);
  }, [list, q]);

  return (
    <div ref={box} role="dialog" aria-label="Pick an item from your Catalogue" className="absolute left-0 top-full z-30 mt-1 w-[min(420px,calc(100vw-48px))] overflow-hidden rounded-2xl border border-[#e2e8f0] bg-white shadow-xl">
      <div className="flex items-center gap-2 border-b border-[#f1f5f9] px-3 py-2.5">
        <Search size={14} className="shrink-0 text-ink-muted" aria-hidden="true" />
        <input
          ref={input}
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search your Catalogue"
          aria-label="Search your Catalogue"
          className="min-w-0 flex-1 bg-transparent text-sm text-ink placeholder:text-ink-muted focus:outline-none"
        />
        <button type="button" onClick={onClose} aria-label="Close" className="rounded-lg p-1 text-ink-muted hover:bg-[#f8fafc] hover:text-ink">
          <X size={14} />
        </button>
      </div>
      <div className="max-h-[60dvh] overflow-y-auto py-1">
        {error ? (
          <p className="px-4 py-6 text-center text-sm text-red-700">{error}</p>
        ) : list === null ? (
          <p className="flex items-center justify-center gap-2 px-4 py-6 text-sm text-ink-muted"><Loader2 size={14} className="animate-spin" /> Loading…</p>
        ) : shown.length === 0 ? (
          <p className="px-4 py-6 text-center text-sm text-ink-muted">{list.length ? "No item matches." : "Your Catalogue has no active items yet."}</p>
        ) : (
          shown.map((item) => {
            const state = catalogPhotoState(item);
            const photo = state === "ok";
            const price = priceLabel(item.price_paise);
            return (
              <button
                key={item.id}
                type="button"
                disabled={!photo}
                onClick={() => onPick(item)}
                className="flex w-full items-center gap-3 px-3 py-2 text-left transition-colors hover:bg-primary-50/60 disabled:cursor-not-allowed disabled:opacity-60 disabled:hover:bg-transparent"
              >
                {photo ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={item.thumbnail_url ?? ""} alt="" loading="lazy" decoding="async" className="h-11 w-11 shrink-0 rounded-lg bg-[#e9edef] object-cover" />
                ) : (
                  <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg bg-[#e9edef] px-1 text-center text-[10px] font-semibold leading-tight text-[#8696a0]">{state === "type" ? "Not usable" : "No photo"}</span>
                )}
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[13.5px] font-semibold text-ink">{item.name}</span>
                  <span className="block text-[12px] text-ink-muted">{price || "No price"}{state === "none" && " · add a photo in Catalogue to use it"}{state === "type" && " · Photo type not supported (use JPG or PNG)"}</span>
                </span>
              </button>
            );
          })
        )}
      </div>
    </div>
  );
}
