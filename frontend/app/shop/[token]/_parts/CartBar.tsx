"use client";

import Link from "next/link";
import { ChevronRight, ShoppingBag } from "lucide-react";
import { rupees } from "@/lib/shopApi";
import { cartCount, useCart } from "./cartStore";

// Sticks to the bottom of the shop list once the cart has something in it.

export function CartBar({ token }: { token: string }) {
  const { cart, saving } = useCart(token);
  const count = cartCount(cart);
  if (!cart || count === 0) return null;
  return (
    <div className="pointer-events-none fixed inset-x-0 bottom-0 z-30 mx-auto w-full max-w-md px-3 pb-[max(12px,env(safe-area-inset-bottom))]">
      <Link
        href={`/shop/${encodeURIComponent(token)}/cart`}
        className="pointer-events-auto flex h-14 items-center gap-3 rounded-2xl bg-[#0E5E52] pl-4 pr-3 text-white shadow-[0_10px_30px_-8px_rgba(14,94,82,.55)] transition active:scale-[.99]"
      >
        <span className="relative flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-white/15">
          <ShoppingBag size={18} aria-hidden />
        </span>
        <span className="min-w-0 flex-1 leading-tight">
          <span className="block text-[13px] font-medium text-white/80">{count} {count === 1 ? "item" : "items"}</span>
          <span className={`block text-[15px] font-bold tabular-nums transition-opacity ${saving ? "opacity-50" : ""}`}>
            {rupees(cart.items_paise)}
          </span>
        </span>
        <span className="flex items-center gap-0.5 text-[15px] font-bold">
          View cart <ChevronRight size={18} aria-hidden />
        </span>
      </Link>
    </div>
  );
}
