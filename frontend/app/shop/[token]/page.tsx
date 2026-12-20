"use client";

import { useEffect, useRef, useState } from "react";
import { useParams } from "next/navigation";
import useSWRInfinite from "swr/infinite";
import { Loader2, MapPin, RotateCcw, Search, ShieldCheck, Truck, X } from "lucide-react";
import { failureMessage, listProducts, saveCode, savedCode, shopGone, useShop, type ProductPage } from "@/lib/shopApi";
import { CartBar } from "./_parts/CartBar";
import { ProductCard } from "./_parts/ProductCard";
import { ClosedOrExpired } from "./_parts/ClosedOrExpired";

// The shop list: search, category chips that scroll sideways, a 2-column grid 20 at a time with
// endless scroll, a trust strip, and the cart bar once something is in the cart.

type PageKey = readonly ["shop-products", string, string, string | null, number];

function useDebounced<T>(value: T, ms: number): T {
  const [out, setOut] = useState(value);
  useEffect(() => {
    const t = window.setTimeout(() => setOut(value), ms);
    return () => window.clearTimeout(t);
  }, [value, ms]);
  return out;
}

export default function ShopListPage() {
  const { token } = useParams<{ token: string }>();
  const { data: shop } = useShop(token);
  const [typed, setTyped] = useState("");
  const q = useDebounced(typed.trim(), 300);
  const [category, setCategory] = useState<string | null>(null);
  // Offers: an offer link (/shop/{token}?code=DIWALI10) keeps its code for checkout.
  const [offerCode, setOfferCode] = useState("");
  useEffect(() => {
    const fromLink = new URLSearchParams(window.location.search).get("code");
    if (fromLink) saveCode(token, fromLink);
    setOfferCode(savedCode(token));
  }, [token]);

  const getKey = (index: number, prev: ProductPage | null): PageKey | null => {
    if (prev && prev.next_offset == null) return null;
    return ["shop-products", token, q, category, index === 0 ? 0 : prev?.next_offset ?? 0];
  };
  const { data, error, size, setSize, isLoading, mutate } = useSWRInfinite<ProductPage>(
    getKey,
    ([, t, query, cat, offset]: PageKey) => listProducts(t, { q: query, category: cat, offset }),
    { revalidateFirstPage: false, revalidateOnFocus: false, shouldRetryOnError: (e) => !shopGone(e) },
  );

  // Deduped: stock can move a product between pages while the customer scrolls.
  const items = (data?.flatMap((p) => p.items) ?? []).filter((p, i, all) => all.findIndex((x) => x.id === p.id) === i);
  const hasMore = !!data && data[data.length - 1]?.next_offset != null;
  const loadingMore = isLoading || (size > 0 && !!data && data[size - 1] === undefined);

  // Load the next 20 when the sentinel under the grid comes near the screen.
  const sentinel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = sentinel.current;
    if (!el || !hasMore || loadingMore) return;
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) void setSize((s) => s + 1);
    }, { rootMargin: "600px 0px" });
    io.observe(el);
    return () => io.disconnect();
  }, [hasMore, loadingMore, setSize]);

  const gone = shopGone(error);
  if (gone) return <ClosedOrExpired kind={gone} />;

  const categories = shop?.categories ?? [];
  const filtered = !!q || !!category;

  return (
    <div className="pb-28">
      {offerCode && (
        <p className="mx-4 mt-4 rounded-xl bg-[#E8F3F0] px-3 py-2.5 text-[13px] font-semibold text-[#0E5E52]" role="status">
          Code {offerCode} will be applied at checkout.
        </p>
      )}
      {shop?.banner_url && (
        <div className="px-4 pt-4">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={shop.banner_url} alt="" decoding="async" className="aspect-[2/1] w-full rounded-2xl bg-[#EEF2F1] object-cover" />
        </div>
      )}

      {shop?.delivery_line && (
        <p className="mx-4 mt-4 flex items-center gap-2 rounded-xl bg-[#E3F1EE] px-3 py-2.5 text-[13px] font-semibold text-[#0E5E52]">
          <Truck size={16} className="shrink-0" aria-hidden /> {shop.delivery_line}
        </p>
      )}

      {/* Search and filters stay under the header while scrolling. */}
      <div className="sticky top-14 z-20 space-y-3 bg-white px-4 pb-3 pt-4">
        <label className="relative block">
          <span className="sr-only">Search products</span>
          <Search size={17} className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-[#7E8784]" aria-hidden />
          <input
            type="search"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            placeholder="Search products"
            enterKeyHint="search"
            className="h-11 w-full rounded-xl border border-[#DCE1DF] bg-[#F7F9F8] pl-10 pr-10 text-[16px] text-[#13201C] outline-none transition placeholder:text-[#7E8784] focus:border-[#0E5E52] focus:bg-white focus:ring-2 focus:ring-[#0E5E52]/15 [&::-webkit-search-cancel-button]:hidden"
          />
          {typed && (
            <button type="button" onClick={() => setTyped("")} aria-label="Clear search"
              className="absolute right-1.5 top-1/2 flex h-8 w-8 -translate-y-1/2 items-center justify-center rounded-full text-[#5F6A66] active:bg-[#EEF2F1]">
              <X size={16} aria-hidden />
            </button>
          )}
        </label>

        {categories.length > 0 && (
          <div className="-mx-4 flex gap-2 overflow-x-auto px-4 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden" role="radiogroup" aria-label="Filter by category">
            {[null, ...categories].map((c) => {
              const on = category === c;
              return (
                <button
                  key={c ?? "_all"}
                  type="button"
                  role="radio"
                  aria-checked={on}
                  onClick={() => setCategory(c)}
                  className={`h-8 shrink-0 rounded-full border px-3.5 text-[13px] font-semibold transition ${on ? "border-[#0E5E52] bg-[#0E5E52] text-white" : "border-[#D2D8D6] bg-white text-[#2E3633] active:bg-[#F1F4F3]"}`}
                >
                  {c ?? "All"}
                </button>
              );
            })}
          </div>
        )}
      </div>

      <section className="px-4" aria-label="Products">
        {error && !items.length ? (
          <div className="py-16 text-center">
            <p className="text-[14px] font-semibold">{failureMessage(error)}</p>
            <button type="button" onClick={() => mutate()} className="mt-4 h-10 rounded-xl border border-[#0E5E52] px-5 text-[14px] font-bold text-[#0E5E52]">
              Try again
            </button>
          </div>
        ) : isLoading && !items.length ? (
          <div className="grid grid-cols-2 gap-x-3 gap-y-6">
            {Array.from({ length: 6 }, (_, i) => (
              <div key={i}>
                <div className="aspect-[4/5] animate-pulse rounded-2xl bg-[#EEF2F1]" />
                <div className="mt-2 h-3.5 w-4/5 animate-pulse rounded bg-[#EEF2F1]" />
                <div className="mt-1.5 h-3.5 w-1/3 animate-pulse rounded bg-[#EEF2F1]" />
              </div>
            ))}
          </div>
        ) : !items.length ? (
          <div className="py-16 text-center">
            <p className="text-[15px] font-semibold">{filtered ? "Nothing matches that." : "No products here yet."}</p>
            {filtered && (
              <button type="button" onClick={() => { setTyped(""); setCategory(null); }}
                className="mt-4 h-10 rounded-xl border border-[#0E5E52] px-5 text-[14px] font-bold text-[#0E5E52]">
                Show all products
              </button>
            )}
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-x-3 gap-y-6">
            {items.map((p) => <ProductCard key={p.id} token={token} product={p} />)}
          </div>
        )}
        <div ref={sentinel} aria-hidden className="h-px" />
        {hasMore && loadingMore && items.length > 0 && (
          <div className="flex justify-center py-6"><Loader2 className="animate-spin text-[#7E8784]" size={22} aria-label="Loading more" /></div>
        )}
      </section>

      {shop && (
        <ul className="mx-4 mt-10 grid grid-cols-1 gap-2.5 border-t border-[#E6E9E8] pt-5 text-[13px] text-[#43504C]">
          {shop.trust.city && (
            <li className="flex items-center gap-2"><MapPin size={15} className="shrink-0 text-[#0E5E52]" aria-hidden /> {shop.shop_name ? `${shop.shop_name}, ` : ""}{shop.trust.city}</li>
          )}
          {shop.return_policy && (
            <li className="flex items-start gap-2"><RotateCcw size={15} className="mt-0.5 shrink-0 text-[#0E5E52]" aria-hidden /> {shop.return_policy}</li>
          )}
          <li className="flex items-center gap-2"><ShieldCheck size={15} className="shrink-0 text-[#0E5E52]" aria-hidden /> Secure payment</li>
        </ul>
      )}

      <CartBar token={token} />
    </div>
  );
}
