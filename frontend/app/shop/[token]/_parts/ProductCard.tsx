"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ImageOff, Loader2, Minus, Plus, Trash2 } from "lucide-react";
import { ShopApiError, failureMessage, rupees, type ProductCardData } from "@/lib/shopApi";
import { findLine, useCart } from "./cartStore";
import { SaleEnds, WasPrice } from "./Offer";

export const MAX_QTY = 10;

// One product in the 2-column shop grid. "+ Add" puts one in the cart; a product with sizes or
// colours (the server asks to pick one) opens its page instead.

export function ProductCard({ token, product }: { token: string; product: ProductCardData }) {
  const router = useRouter();
  const { cart, setLine } = useCart(token);
  const [adding, setAdding] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const noticeTimer = useRef<number | null>(null);
  useEffect(() => () => { if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current); }, []);
  const href = `/shop/${encodeURIComponent(token)}/p/${encodeURIComponent(product.id)}`;
  const inCart = findLine(cart, product.id, null);

  function tell(err: unknown) {
    setNotice(failureMessage(err));
    if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => setNotice(null), 3500);
  }

  async function add() {
    setAdding(true);
    setNotice(null);
    try {
      // No optimistic line here: if the product needs a size the server says so and we open its page.
      await setLine(product.id, null, 1);
    } catch (err) {
      // A refusal (usually "pick a size") is answered on the product page; anything else is said here.
      if (err instanceof ShopApiError && (err.failure.kind === "conflict" || err.failure.kind === "missing")) router.push(href);
      else tell(err);
    } finally {
      setAdding(false);
    }
  }

  return (
    <article className="flex min-w-0 flex-col">
      <Link href={href} className="group relative block overflow-hidden rounded-2xl bg-[#F1F4F3]" aria-label={product.name}>
        <div className="aspect-[4/5] w-full">
          {product.photo_url ? (
            // eslint-disable-next-line @next/next/no-img-element
            <img
              src={product.photo_url}
              alt=""
              loading="lazy"
              decoding="async"
              className={`h-full w-full object-cover transition duration-300 group-active:scale-[1.02] ${product.sold_out ? "opacity-55 grayscale" : ""}`}
            />
          ) : (
            <span className="flex h-full w-full items-center justify-center text-[#A7B3AF]"><ImageOff size={26} strokeWidth={1.5} aria-hidden /></span>
          )}
        </div>
        {product.sold_out ? (
          <span className="absolute left-2 top-2 rounded-md bg-[#13201C]/85 px-2 py-0.5 text-[11px] font-bold text-white">Sold out</span>
        ) : product.left != null ? (
          <span className="absolute left-2 top-2 rounded-md bg-white px-2 py-0.5 text-[11px] font-bold text-[#A1321F] shadow-sm">Only {product.left} left</span>
        ) : null}
      </Link>

      <Link href={href} className="mt-2 line-clamp-2 min-h-[2.5em] text-[13px] font-semibold leading-[1.25] text-[#13201C]">
        {product.name}
      </Link>
      <p className="mt-0.5 flex items-baseline gap-1.5">
        <span className="text-[15px] font-bold tabular-nums text-[#13201C]">{rupees(product.price_paise)}</span>
        <WasPrice paise={product.was_paise} className="text-[12.5px]" />
      </p>
      <SaleEnds iso={product.sale_ends_at} />

      <div className="mt-2">
        {product.sold_out ? (
          <Link href={href} className="flex h-11 w-full items-center justify-center rounded-xl border border-[#D7E0DD] text-[13px] font-semibold text-[#5F6A66]">
            Notify me
          </Link>
        ) : inCart ? (
          <QtyStepper
            qty={inCart.qty}
            label={product.name}
            onChange={(qty) => { setNotice(null); void setLine(product.id, null, qty).catch(tell); }}
          />
        ) : (
          <button
            type="button"
            onClick={add}
            disabled={adding}
            className="flex h-11 w-full items-center justify-center gap-1 rounded-xl border border-[#0E5E52] text-[13px] font-bold text-[#0E5E52] transition active:bg-[#E3F1EE] disabled:opacity-60"
          >
            {adding ? <Loader2 size={16} className="animate-spin" aria-hidden /> : <Plus size={16} strokeWidth={2.5} aria-hidden />}
            Add
          </button>
        )}
        {notice && <p className="mt-1.5 text-[12px] font-semibold leading-snug text-[#A1321F]" role="alert">{notice}</p>}
      </div>
    </article>
  );
}

/** − qty + ; at 1 the minus becomes a bin that removes the line. Buttons are 44px touch targets. */
export function QtyStepper({ qty, label, onChange }: { qty: number; label: string; onChange: (qty: number) => void }) {
  const h = "h-11";
  const btn = `flex ${h} w-11 items-center justify-center text-[#0E5E52] transition active:bg-[#E3F1EE] disabled:text-[#B9C2BF]`;
  return (
    <div className={`flex ${h} w-full items-center justify-between overflow-hidden rounded-xl border border-[#0E5E52] bg-white`}>
      <button type="button" className={btn} onClick={() => onChange(qty - 1)} aria-label={qty <= 1 ? `Remove ${label}` : `One less ${label}`}>
        {qty <= 1 ? <Trash2 size={15} aria-hidden /> : <Minus size={16} strokeWidth={2.5} aria-hidden />}
      </button>
      <span className="min-w-6 text-center text-[14px] font-bold tabular-nums text-[#13201C]" aria-live="polite">{qty}</span>
      <button type="button" className={btn} onClick={() => onChange(qty + 1)} disabled={qty >= MAX_QTY} aria-label={`One more ${label}`}>
        <Plus size={16} strokeWidth={2.5} aria-hidden />
      </button>
    </div>
  );
}
