"use client";

import { useEffect } from "react";
import Link from "next/link";
import { useParams, usePathname } from "next/navigation";
import { Lock, RefreshCw, ShoppingBag, WifiOff, X } from "lucide-react";
import { failureMessage, shopGone, useShop } from "@/lib/shopApi";
import { ClosedOrExpired } from "./ClosedOrExpired";
import { cartCount, useCart } from "./cartStore";

// The customer's shop, opened from WhatsApp (its in-app browser). No dashboard chrome, always light,
// one phone-width column. X closes the in-app browser; where a page can't close itself it goes back.

function closeShop() {
  window.close();
  window.setTimeout(() => {
    if (!document.hidden) window.history.back();
  }, 250);
}

export function ShopFrame({ children }: { children: React.ReactNode }) {
  const { token } = useParams<{ token: string }>();
  const pathname = usePathname();
  const { data: shop, error, mutate } = useShop(token);
  const gone = shopGone(error);
  const base = `/shop/${encodeURIComponent(token)}`;
  const showCart = !gone && !!shop && !/\/(cart|order)(\/|$)/.test(pathname ?? "");

  useEffect(() => {
    if (shop?.shop_name) document.title = shop.shop_name;
  }, [shop?.shop_name]);

  return (
    <div className="min-h-screen bg-[#E9EEEC] text-[#13201C] [color-scheme:light]">
      <div className="mx-auto flex min-h-screen w-full max-w-md flex-col bg-white shadow-[0_0_0_1px_rgba(19,32,28,.04),0_12px_40px_rgba(19,32,28,.08)]">
        <header className="sticky top-0 z-40 flex h-14 items-center gap-2 border-b border-[#E6E9E8] bg-white/95 px-2 backdrop-blur supports-[backdrop-filter]:bg-white/85">
          <button
            type="button"
            onClick={closeShop}
            aria-label="Close the shop"
            className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-[#13201C] transition active:bg-[#F1F4F3]"
          >
            <X size={20} aria-hidden />
          </button>
          <Link href={base} className="min-w-0 flex-1 leading-tight">
            {shop ? (
              <span className="block truncate font-heading text-[15px] font-bold">{shop.shop_name || "Shop"}</span>
            ) : error ? null : (
              <span className="block h-4 w-32 animate-pulse rounded bg-[#EEF2F1]" />
            )}
            <span className="mt-0.5 flex items-center gap-1 text-[11px] font-medium text-[#5F6A66]">
              <Lock size={10} strokeWidth={2.5} aria-hidden /> Secure shop page
            </span>
          </Link>
          {showCart && <HeaderCart token={token} href={`${base}/cart`} />}
        </header>

        {gone ? (
          <ClosedOrExpired kind={gone} />
        ) : error && !shop ? (
          <div className="flex flex-1 flex-col items-center justify-center px-8 py-24 text-center">
            <WifiOff size={28} className="text-[#5F6A66]" aria-hidden />
            <p className="mt-4 text-[15px] font-semibold">{failureMessage(error)}</p>
            <button
              type="button"
              onClick={() => mutate()}
              className="mt-5 inline-flex h-11 items-center gap-2 rounded-xl border border-[#0E5E52] px-5 text-[14px] font-bold text-[#0E5E52]"
            >
              <RefreshCw size={16} aria-hidden /> Try again
            </button>
          </div>
        ) : (
          <main className="flex flex-1 flex-col">{children}</main>
        )}
      </div>
    </div>
  );
}

function HeaderCart({ token, href }: { token: string; href: string }) {
  const { cart } = useCart(token);
  const count = cartCount(cart);
  return (
    <Link
      href={href}
      aria-label={count ? `Cart, ${count} ${count === 1 ? "item" : "items"}` : "Cart"}
      className="relative flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-[#13201C] transition active:bg-[#F1F4F3]"
    >
      <ShoppingBag size={20} aria-hidden />
      {count > 0 && (
        <span className="absolute right-0.5 top-0.5 flex h-[18px] min-w-[18px] items-center justify-center rounded-full bg-[#0E5E52] px-1 text-[10.5px] font-bold tabular-nums text-white ring-2 ring-white">
          {count > 99 ? "99+" : count}
        </span>
      )}
    </Link>
  );
}
