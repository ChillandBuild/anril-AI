"use client";

import { useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import useSWR from "swr";
import { ArrowLeft, Bell, Check, ImageOff, Loader2, MessageCircle, RotateCcw, Truck } from "lucide-react";
import {
  ShopApiError, failureMessage, getProduct, joinWaitlist, rupees, shopGone, useShop,
  type ProductDetail,
} from "@/lib/shopApi";
import { SizeChips } from "../../_parts/SizeChips";
import { findLine, useCart } from "../../_parts/cartStore";
import { MAX_QTY } from "../../_parts/ProductCard";
import { ClosedOrExpired } from "../../_parts/ClosedOrExpired";
import { SaleEnds, WasPrice } from "../../_parts/Offer";

// One product: photos to swipe, price, size/colour chips (sold out greyed with "Notify me when back"),
// delivery and return lines, "Talk to us", and a sticky "Add to cart" / "Buy now".

export default function ShopProductPage() {
  const { token, itemId } = useParams<{ token: string; itemId: string }>();
  const { data: shop } = useShop(token);
  const { data: item, error } = useSWR<ProductDetail, ShopApiError>(
    ["shop-product", token, itemId],
    () => getProduct(token, itemId),
    { revalidateOnFocus: false, shouldRetryOnError: (e) => !shopGone(e) },
  );
  const base = `/shop/${encodeURIComponent(token)}`;

  const gone = shopGone(error);
  if (gone) return <ClosedOrExpired kind={gone} />;
  if (error && !item) {
    const missing = error.failure?.kind === "missing";
    return (
      <div className="flex flex-1 flex-col items-center justify-center px-8 py-24 text-center">
        <p className="text-[15px] font-semibold">{missing ? "This product isn't in the shop any more." : failureMessage(error)}</p>
        <Link href={base} className="mt-5 inline-flex h-11 items-center rounded-xl border border-[#0E5E52] px-5 text-[14px] font-bold text-[#0E5E52]">
          See all products
        </Link>
      </div>
    );
  }
  if (!item) {
    return (
      <div aria-busy="true">
        <div className="aspect-square w-full animate-pulse bg-[#EEF2F1]" />
        <div className="space-y-3 p-4">
          <div className="h-6 w-3/4 animate-pulse rounded bg-[#EEF2F1]" />
          <div className="h-6 w-1/4 animate-pulse rounded bg-[#EEF2F1]" />
        </div>
      </div>
    );
  }
  return <ProductView key={item.id} token={token} item={item} base={base} whatsapp={shop?.whatsapp ?? null}
    deliveryLine={shop?.delivery_line ?? null} returnPolicy={shop?.return_policy ?? null} />;
}

function ProductView({ token, item, base, whatsapp, deliveryLine, returnPolicy }: {
  token: string; item: ProductDetail; base: string; whatsapp: string | null;
  deliveryLine: string | null; returnPolicy: string | null;
}) {
  const router = useRouter();
  const { cart, setLine } = useCart(token);
  const [variantId, setVariantId] = useState<string | null>(item.options.length === 1 ? item.options[0].variant_id : null);
  const [nudge, setNudge] = useState<string | null>(null);
  const [busy, setBusy] = useState<"add" | "buy" | "notify" | null>(null);
  const [added, setAdded] = useState(false);
  const [notified, setNotified] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const chipsRef = useRef<HTMLDivElement>(null);

  const hasOptions = item.options.length > 0;
  const picked = item.options.find((o) => o.variant_id === variantId) ?? null;
  const prices = useMemo(() => item.options.map((o) => o.price_paise), [item.options]);
  const lowest = prices.length ? Math.min(...prices) : item.price_paise;
  const varies = prices.some((p) => p !== lowest);
  const price = picked ? picked.price_paise : lowest;
  const shown = picked ?? (hasOptions ? item.options.find((o) => o.price_paise === lowest) : null);
  const was = shown ? shown.was_paise : item.was_paise;
  const left = picked ? picked.left : hasOptions ? null : item.left;
  const soldOut = picked
    ? picked.available === 0
    : hasOptions ? item.options.every((o) => o.available === 0) : item.available === 0;
  const line = findLine(cart, item.id, hasOptions ? variantId : null);
  const talk = whatsapp ? `https://wa.me/${whatsapp}?text=${encodeURIComponent(`Hi! A question about ${item.name}`)}` : null;

  function needPick(): boolean {
    if (!hasOptions || picked) return false;
    const sizes = item.options.some((o) => o.size);
    setNudge(sizes ? "Pick a size first." : "Pick a colour first.");
    chipsRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    return true;
  }

  async function put(qty: number) {
    await setLine(item.id, hasOptions ? variantId : null, qty, {
      name: item.name, photo_url: item.photos[0] ?? null, unit_price_paise: price,
      label: picked ? [picked.size, picked.colour].filter(Boolean).join(" / ") : "",
    });
  }

  async function addToCart() {
    if (needPick()) return;
    setBusy("add");
    setProblem(null);
    try {
      await put(Math.min((line?.qty ?? 0) + 1, MAX_QTY));
      setAdded(true);
      window.setTimeout(() => setAdded(false), 1800);
    } catch (e) {
      setProblem(failureMessage(e));
    } finally {
      setBusy(null);
    }
  }

  async function buyNow() {
    if (needPick()) return;
    setBusy("buy");
    setProblem(null);
    try {
      if (!line) await put(1);
      router.push(`${base}/cart`);
    } catch (e) {
      setProblem(failureMessage(e));
      setBusy(null);
    }
  }

  async function notify() {
    setBusy("notify");
    setProblem(null);
    try {
      await joinWaitlist(token, item.id, picked?.variant_id ?? null);
      setNotified(true);
    } catch (e) {
      const missing = e instanceof ShopApiError && e.failure.kind === "missing";
      setProblem(missing ? "This product isn't available any more." : failureMessage(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="pb-32">
      <Gallery photos={item.photos} name={item.name} back={base} />

      <div className="space-y-5 px-4 pt-4">
        <div>
          <h1 className="font-heading text-[20px] font-bold leading-snug text-[#13201C]">{item.name}</h1>
          <p className="mt-1 flex items-baseline gap-1.5">
            {varies && !picked && <span className="text-[13px] font-medium text-[#5F6A66]">From</span>}
            <span className="font-heading text-[22px] font-bold tabular-nums text-[#13201C]">{rupees(price)}</span>
            <WasPrice paise={was} className="text-[15px]" />
          </p>
          {was ? <SaleEnds iso={item.sale_ends_at} className="mt-1" /> : null}
          {soldOut ? (
            <p className="mt-1.5 text-[13px] font-semibold text-[#A1321F]">{picked && hasOptions ? "Sold out in this choice" : "Sold out"}</p>
          ) : left != null ? (
            <p className="mt-1.5 text-[13px] font-semibold text-[#A1321F]">Only {left} left</p>
          ) : null}
        </div>

        {hasOptions && (
          <div ref={chipsRef} className="scroll-mt-20">
            <SizeChips options={item.options} value={variantId}
              onChange={(v) => { setVariantId(v); setNudge(null); setProblem(null); setNotified(false); }} nudge={nudge} />
          </div>
        )}

        {(deliveryLine || returnPolicy) && (
          <div className="divide-y divide-[#E6E9E8] rounded-2xl border border-[#E3E7E5] text-[13.5px]">
            {deliveryLine && (
              <p className="flex items-start gap-2.5 px-3.5 py-3 font-semibold text-[#13201C]">
                <Truck size={17} className="mt-px shrink-0 text-[#0E5E52]" aria-hidden /> {deliveryLine}
              </p>
            )}
            {returnPolicy && (
              <p className="flex items-start gap-2.5 px-3.5 py-3 text-[#43504C]">
                <RotateCcw size={16} className="mt-0.5 shrink-0 text-[#0E5E52]" aria-hidden /> {returnPolicy}
              </p>
            )}
          </div>
        )}

        {item.description && (
          <p className="whitespace-pre-line text-[14px] leading-relaxed text-[#43504C]">{item.description}</p>
        )}

        {talk && (
          <a href={talk} rel="noreferrer" className="inline-flex h-10 items-center gap-2 rounded-xl px-1 text-[14px] font-bold text-[#0E5E52]">
            <MessageCircle size={18} aria-hidden /> Talk to us
          </a>
        )}
      </div>

      <div className="fixed inset-x-0 bottom-0 z-30 mx-auto w-full max-w-md border-t border-[#E6E9E8] bg-white px-3 pt-3 pb-[max(12px,env(safe-area-inset-bottom))]">
        {problem && <p className="mb-2.5 rounded-xl bg-[#FFF3D6] px-3 py-2 text-[13px] font-semibold text-[#5A3D00]" role="alert">{problem}</p>}
        {soldOut ? (
          <button type="button" onClick={notify} disabled={busy !== null || notified}
            className="flex h-12 w-full items-center justify-center gap-2 rounded-xl bg-[#0E5E52] text-[15px] font-bold text-white transition active:bg-[#0B4C42] disabled:opacity-90">
            {busy === "notify" ? <Loader2 size={18} className="animate-spin" aria-hidden />
              : notified ? <Check size={18} aria-hidden /> : <Bell size={18} aria-hidden />}
            {notified ? "We'll tell you on WhatsApp when it's back" : "Notify me when back"}
          </button>
        ) : (
          <div className="grid grid-cols-2 gap-2.5">
            {line && !added ? (
              <Link href={`${base}/cart`} className="flex h-12 items-center justify-center rounded-xl border border-[#0E5E52] text-[15px] font-bold text-[#0E5E52] active:bg-[#E3F1EE]">
                Go to cart
              </Link>
            ) : (
              <button type="button" onClick={addToCart} disabled={busy !== null}
                className="flex h-12 items-center justify-center gap-1.5 rounded-xl border border-[#0E5E52] text-[15px] font-bold text-[#0E5E52] transition active:bg-[#E3F1EE] disabled:opacity-60">
                {busy === "add" ? <Loader2 size={18} className="animate-spin" aria-hidden /> : added ? <Check size={18} aria-hidden /> : null}
                {added ? "Added" : "Add to cart"}
              </button>
            )}
            <button type="button" onClick={buyNow} disabled={busy !== null}
              className="flex h-12 items-center justify-center gap-1.5 rounded-xl bg-[#0E5E52] text-[15px] font-bold text-white transition active:bg-[#0B4C42] disabled:opacity-60">
              {busy === "buy" && <Loader2 size={18} className="animate-spin" aria-hidden />}
              Buy now
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

function Gallery({ photos, name, back }: { photos: string[]; name: string; back: string }) {
  const [at, setAt] = useState(0);
  return (
    <div className="relative bg-[#F1F4F3]">
      {photos.length ? (
        <div
          className="flex aspect-square w-full snap-x snap-mandatory overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
          onScroll={(e) => {
            const el = e.currentTarget;
            setAt(Math.round(el.scrollLeft / Math.max(el.clientWidth, 1)));
          }}
          aria-label={`${name} photos`}
        >
          {photos.map((url, i) => (
            // eslint-disable-next-line @next/next/no-img-element
            <img key={url + i} src={url} alt={i === 0 ? name : ""} loading={i === 0 ? "eager" : "lazy"} decoding="async"
              className="h-full w-full shrink-0 snap-center object-cover" />
          ))}
        </div>
      ) : (
        <div className="flex aspect-square w-full items-center justify-center text-[#A7B3AF]"><ImageOff size={40} strokeWidth={1.25} aria-hidden /></div>
      )}
      <Link href={back} aria-label="Back to all products"
        className="absolute left-3 top-3 flex h-11 w-11 items-center justify-center rounded-full bg-white/95 text-[#13201C] shadow-[0_2px_10px_rgba(0,0,0,.12)]">
        <ArrowLeft size={19} aria-hidden />
      </Link>
      {photos.length > 1 && (
        <div className="absolute bottom-3 left-1/2 flex -translate-x-1/2 gap-1.5 rounded-full bg-black/25 px-2 py-1.5">
          {photos.map((_, i) => (
            <span key={i} className={`h-1.5 rounded-full bg-white transition-all ${i === at ? "w-4" : "w-1.5 opacity-60"}`} />
          ))}
        </div>
      )}
    </div>
  );
}
