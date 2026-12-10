"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import useSWR, { useSWRConfig } from "swr";
import { CheckCircle2, Clock3, Loader2, MessageCircle, Phone, RefreshCw, XCircle } from "lucide-react";
import { failureMessage, getOrder, payOrderOnline, rupees, shopGone, useShop, type OrderState, type OrderStatus, type ShopApiError } from "@/lib/shopApi";
import { cartKey, clearPending, pendingDone, readPending } from "../../_parts/cartStore";
import { ClosedOrExpired } from "../../_parts/ClosedOrExpired";

// After paying (Razorpay sends the browser here) or placing a COD order. The redirect is never trusted:
// "Payment received" shows only once the webhook has marked the order paid. While waiting it re-checks
// every 3 seconds for up to a minute.

const POLL_MS = 3000;
const POLL_FOR_MS = 60_000;

const COPY: Record<OrderState, string> = {
  paid: "Payment received. Your invoice is on WhatsApp.",
  waiting: "Waiting for payment confirmation…",
  cod_waiting_confirm: "Check WhatsApp and tap Confirm within 2 hours.",
  cod_call_confirm: "Order placed. We'll call you to confirm it.",
  cod_confirmed: "Order confirmed. We'll get it ready.",
  cancelled: "This order was cancelled.",
};

export default function ShopOrderPage() {
  const { token, billToken } = useParams<{ token: string; billToken: string }>();
  const base = `/shop/${encodeURIComponent(token)}`;
  const { data: shop } = useShop(token);
  const { mutate: mutateGlobal } = useSWRConfig();
  const pollFrom = useRef(Date.now());
  const [gaveUp, setGaveUp] = useState(false);
  // Back from paying a cash on delivery order online: wait (up to a minute) for the payment to be confirmed.
  const [backFromPay, setBackFromPay] = useState(false);
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("razorpay_payment_link_status") === "paid") setBackFromPay(true);
  }, []);
  const [paying, setPaying] = useState(false);
  const [payProblem, setPayProblem] = useState<string | null>(null);

  const { data: order, error, mutate, isValidating } = useSWR<OrderStatus, ShopApiError>(
    ["shop-order", token, billToken],
    () => getOrder(token, billToken),
    {
      refreshInterval: (latest) =>
        (latest?.state === "waiting" || (backFromPay && latest?.state !== "paid" && latest?.state !== "cancelled"))
          && Date.now() - pollFrom.current < POLL_FOR_MS ? POLL_MS : 0,
      shouldRetryOnError: (e) => !shopGone(e),
    },
  );

  // Stop showing a spinner after the minute is up; "Check again" starts another minute.
  useEffect(() => {
    if (order?.state !== "waiting" || gaveUp) return;
    const t = window.setTimeout(() => setGaveUp(true), Math.max(POLL_FOR_MS - (Date.now() - pollFrom.current), 0));
    return () => window.clearTimeout(t);
  }, [order?.state, gaveUp]);

  // The server empties the cart when the order is placed.
  const state = order?.state;
  useEffect(() => {
    if (state) void mutateGlobal(cartKey(token));
    // Settled: the cart page stops offering "You have an order waiting for payment" for it.
    if (state && pendingDone(state) && readPending(token)?.bill_token === billToken) clearPending(token);
  }, [state, mutateGlobal, token, billToken]);

  const gone = shopGone(error);
  if (gone) return <ClosedOrExpired kind={gone} />;

  if (!order) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center px-8 py-24 text-center">
        {error ? (
          <>
            <p className="text-[15px] font-semibold">{error.failure?.kind === "missing" ? "We couldn't find this order." : failureMessage(error)}</p>
            <Link href={base} className="mt-5 inline-flex h-11 items-center rounded-xl border border-[#0E5E52] px-5 text-[14px] font-bold text-[#0E5E52]">Back to the shop</Link>
          </>
        ) : <Loader2 className="animate-spin text-[#7E8784]" aria-label="Loading your order" />}
      </div>
    );
  }

  const tone = {
    paid: { Icon: CheckCircle2, ring: "bg-[#DFF1E4] text-[#155A2B]" },
    cod_confirmed: { Icon: CheckCircle2, ring: "bg-[#DFF1E4] text-[#155A2B]" },
    waiting: { Icon: Clock3, ring: "bg-[#FFF3D6] text-[#684100]" },
    cod_waiting_confirm: { Icon: MessageCircle, ring: "bg-[#E3F1EE] text-[#0E5E52]" },
    cod_call_confirm: { Icon: Phone, ring: "bg-[#E3F1EE] text-[#0E5E52]" },
    cancelled: { Icon: XCircle, ring: "bg-[#FBE4E1] text-[#A1321F]" },
  }[order.state];
  const waiting = order.state === "waiting" || (backFromPay && order.state !== "paid" && order.state !== "cancelled");
  const cashOrder = order.payment === "cod" && order.state !== "paid" && order.state !== "cancelled";

  async function payOnline() {
    if (paying) return;
    setPaying(true);
    setPayProblem(null);
    try {
      const out = await payOrderOnline(token, billToken);
      window.location.href = out.pay_url; // Razorpay brings the customer back here
    } catch (e) {
      setPaying(false);
      setPayProblem(failureMessage(e));
      void mutate(); // it may have shipped or the shop may have stopped online payments
    }
  }
  const chat = shop?.whatsapp ? `https://wa.me/${shop.whatsapp}` : null;

  return (
    <div className="flex flex-1 flex-col px-4 pb-10 pt-10">
      <div className="flex flex-col items-center text-center" aria-live="polite">
        <span className={`flex h-[72px] w-[72px] items-center justify-center rounded-full ${tone.ring}`}>
          {waiting && !gaveUp ? <Loader2 size={32} className="animate-spin" aria-hidden /> : <tone.Icon size={34} strokeWidth={1.75} aria-hidden />}
        </span>
        <h1 className="mt-5 max-w-[19rem] font-heading text-[19px] font-bold leading-snug text-[#13201C]">{COPY[order.state]}</h1>
        {waiting && gaveUp && (
          <>
            <p className="mt-2 max-w-[19rem] text-[13.5px] text-[#5F6A66]">If you paid, your invoice will come on WhatsApp once the payment is confirmed.</p>
            <button type="button" disabled={isValidating}
              onClick={() => { pollFrom.current = Date.now(); setGaveUp(false); void mutate(); }}
              className="mt-4 inline-flex h-10 items-center gap-2 rounded-xl border border-[#0E5E52] px-4 text-[14px] font-bold text-[#0E5E52] disabled:opacity-60">
              <RefreshCw size={15} className={isValidating ? "animate-spin" : ""} aria-hidden /> Check again
            </button>
          </>
        )}
      </div>

      <section className="mt-8 rounded-2xl border border-[#E3E7E5] p-4" aria-label="Order details">
        <div className="flex items-baseline justify-between">
          <p className="font-heading text-[15px] font-bold">Order {order.number}</p>
          <p className="text-[12.5px] font-semibold text-[#5F6A66]">{order.payment === "cod" ? "Cash on delivery" : "Pay online"}</p>
        </div>
        <ul className="mt-3 space-y-1.5 text-[14px] text-[#43504C]">
          {order.items.map((it, i) => (
            <li key={`${it.name}-${i}`} className="flex justify-between gap-3">
              <span className="min-w-0">{it.name}</span>
              <span className="shrink-0 tabular-nums">× {it.qty}</span>
            </li>
          ))}
        </ul>
        <div className="mt-3 flex items-baseline justify-between border-t border-[#E6E9E8] pt-3">
          <span className="text-[14px] font-bold">Total</span>
          <span className="font-heading text-[17px] font-bold tabular-nums">{rupees(order.total_paise)}</span>
        </div>
      </section>

      {cashOrder && !waiting && (
        <section className="mt-4 rounded-2xl bg-[#F7F9F8] p-4" aria-label="How to pay">
          {order.can_pay_online && order.pay_online_paise ? (
            <>
              <p className="text-[14px] font-semibold text-[#13201C]">Pay in cash when it arrives, or pay online now.</p>
              {order.pay_online_paise < order.total_paise && (
                <p className="mt-0.5 text-[12.5px] text-[#5F6A66]">Paying online, there&apos;s no cash on delivery charge.</p>
              )}
              {payProblem && <p className="mt-2.5 rounded-xl bg-[#FFF3D6] px-3 py-2 text-[13px] font-semibold text-[#5A3D00]" role="alert">{payProblem}</p>}
              <button type="button" onClick={payOnline} disabled={paying}
                className="mt-3 flex h-11 w-full items-center justify-center gap-2 rounded-xl border border-[#0E5E52] text-[15px] font-bold tabular-nums text-[#0E5E52] active:bg-[#EEF5F3] disabled:opacity-60">
                {paying && <Loader2 size={16} className="animate-spin" aria-hidden />}
                {paying ? "Opening payment…" : `Pay ${rupees(order.pay_online_paise)} online now`}
              </button>
            </>
          ) : (
            <p className="text-[14px] font-semibold text-[#13201C]">Pay in cash when it arrives.</p>
          )}
        </section>
      )}

      <div className="mt-6 space-y-2.5">
        {chat && (
          <a href={chat} rel="noreferrer" className="flex h-12 w-full items-center justify-center gap-2 rounded-xl bg-[#0E5E52] text-[15px] font-bold text-white active:bg-[#0B4C42]">
            <MessageCircle size={18} aria-hidden /> Back to WhatsApp
          </a>
        )}
        <Link href={base} className="flex h-12 w-full items-center justify-center rounded-xl border border-[#D7E0DD] text-[15px] font-bold text-[#13201C] active:bg-[#F7F9F8]">
          Continue shopping
        </Link>
      </div>
    </div>
  );
}
