"use client";

import { useCallback, useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { CheckCircle2, Clock3, Loader2, Lock, MessageCircle, RefreshCw, ShoppingBag, XCircle } from "lucide-react";
import { confirmPay, getPayPage, loadCheckout, PayApiError, rupees, startPay, type PayPage } from "@/lib/payPageApi";

// Anril's own pay page, opened from the WhatsApp "Pay here" link. Pay opens Razorpay Checkout
// with the customer's phone filled in. "Paid" shows only once the server has checked the payment
// with Razorpay itself; the browser's word changes nothing.

// Back to WhatsApp, from a test on a real phone (26 Dec): no page button lands in the chat at once.
// whatsapp:// opens it after WhatsApp's 1-2 s number lookup, in WhatsApp's own browser and in
// Chrome; a page can't close WhatsApp's browser (window.close does nothing). Only WhatsApp's X
// and the phone's back are instant, so the page says so. A computer has no whatsapp:// handler
// for certain: wa.me there. The jump is in the tap itself: Chrome keeps a later jump.
function backToChat(phone: string) {
  const onPhone = /Android|iPhone|iPad/i.test(navigator.userAgent);
  window.location.href = onPhone ? `whatsapp://send?phone=${phone}` : `https://wa.me/${phone}`;
}

// The WhatsApp shop's order page, when the shop sent the customer here (?back=/shop/…/order/…).
// Only that exact path on this site: never a way out to another site.
const SHOP_BACK = /^\/shop\/[A-Za-z0-9_-]{8,64}\/order\/[A-Za-z0-9_-]{16,64}$/;

type RzpResponse = { razorpay_payment_id: string; razorpay_order_id: string };
type RzpInstance = { open: () => void; on: (event: string, fn: () => void) => void };
type RzpCtor = new (options: Record<string, unknown>) => RzpInstance;

export default function PayPageView() {
  const { token } = useParams<{ token: string }>();
  const [page, setPage] = useState<PayPage | null>(null);
  const [loadError, setLoadError] = useState<PayApiError | null>(null);
  const [busy, setBusy] = useState<"" | "opening" | "confirming">("");
  const [problem, setProblem] = useState<string | null>(null);
  const [unconfirmed, setUnconfirmed] = useState<{ order: string; payment: string } | null>(null);
  const [shopBack, setShopBack] = useState<string | null>(null);
  useEffect(() => {
    const back = new URLSearchParams(window.location.search).get("back") || "";
    setShopBack(SHOP_BACK.test(back) ? back : null);
  }, []);

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      setPage(await getPayPage(token));
    } catch (e) {
      setLoadError(e instanceof PayApiError ? e : new PayApiError("Couldn't load this payment.", 0));
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (page?.business) document.title = `Pay ${page.business}`;
  }, [page?.business]);

  async function confirm(order: string, payment: string) {
    setBusy("confirming");
    setProblem(null);
    try {
      setPage(await confirmPay(token, order, payment));
      setUnconfirmed(null);
    } catch (e) {
      setUnconfirmed({ order, payment });
      setProblem(e instanceof PayApiError ? e.message : "Couldn't confirm the payment yet.");
    } finally {
      setBusy("");
    }
  }

  async function pay() {
    if (busy) return;
    setBusy("opening");
    setProblem(null);
    try {
      const start = await startPay(token);
      await loadCheckout();
      const Razorpay = (window as unknown as { Razorpay: RzpCtor }).Razorpay;
      const rzp = new Razorpay({
        key: start.key,
        order_id: start.order_id,
        amount: start.amount_paise,
        currency: "INR",
        name: start.business,
        description: start.description,
        prefill: start.prefill,
        theme: { color: "#0E5E52" },
        handler: (r: RzpResponse) => void confirm(r.razorpay_order_id, r.razorpay_payment_id),
        modal: { ondismiss: () => setBusy("") },
      });
      rzp.on("payment.failed", () => setProblem("The payment didn't go through. You can try again."));
      rzp.open();
    } catch (e) {
      setBusy("");
      setProblem(e instanceof PayApiError ? e.message : "Couldn't open the payment. Try again.");
      void load(); // it may have been paid or expired meanwhile
    }
  }

  if (!page) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center px-8 py-24 text-center">
        {loadError ? (
          <>
            <p className="text-[15px] font-semibold">{loadError.status === 404 ? "This payment link is not valid." : loadError.message}</p>
            {loadError.status !== 404 && (
              <button type="button" onClick={() => void load()}
                className="mt-5 inline-flex h-11 items-center gap-2 rounded-xl border border-[#0E5E52] px-5 text-[14px] font-bold text-[#0E5E52]">
                <RefreshCw size={15} aria-hidden /> Try again
              </button>
            )}
          </>
        ) : <Loader2 className="animate-spin text-[#7E8784]" aria-label="Loading the payment" />}
      </div>
    );
  }

  const chat = page.whatsapp ? `https://wa.me/${page.whatsapp}` : null;
  const done = page.state === "paid" || page.state === "part_paid";
  const head = {
    open: { Icon: Lock, ring: "bg-[#E3F1EE] text-[#0E5E52]", title: `Pay ${rupees(page.amount_paise)} to ${page.business}` },
    paid: { Icon: CheckCircle2, ring: "bg-[#DFF1E4] text-[#155A2B]", title: page.is_booking ? "Paid, booking confirmed" : "Payment received" },
    part_paid: { Icon: CheckCircle2, ring: "bg-[#DFF1E4] text-[#155A2B]", title: page.is_booking ? "Advance paid, booking confirmed" : "Payment received" },
    expired: { Icon: Clock3, ring: "bg-[#FFF3D6] text-[#684100]", title: "This payment link has expired" },
    closed: { Icon: XCircle, ring: "bg-[#FBE4E1] text-[#A1321F]", title: "This order was cancelled" },
  }[page.state];
  const sub = {
    open: null,
    paid: "Thank you! Your receipt is on WhatsApp.",
    part_paid: `Thank you! Balance ${rupees(page.balance_paise)}.`,
    expired: "Message us on WhatsApp and we'll send a new one.",
    closed: "Nothing more to pay. Message us on WhatsApp if this is a mistake.",
  }[page.state];

  return (
    <div className="flex flex-1 flex-col px-4 pb-10 pt-10">
      <div className="flex flex-col items-center text-center" aria-live="polite">
        <span className={`flex h-[72px] w-[72px] items-center justify-center rounded-full ${head.ring}`}>
          {busy === "confirming" ? <Loader2 size={32} className="animate-spin" aria-hidden /> : <head.Icon size={34} strokeWidth={1.75} aria-hidden />}
        </span>
        <h1 className="mt-5 max-w-[19rem] font-heading text-[19px] font-bold leading-snug">
          {busy === "confirming" ? "Confirming your payment…" : head.title}
        </h1>
        {sub && busy !== "confirming" && <p className="mt-2 max-w-[19rem] text-[13.5px] text-[#5F6A66]">{sub}</p>}
      </div>

      <section className="mt-8 rounded-2xl border border-[#E3E7E5] p-4" aria-label="Order details">
        <div className="flex items-baseline justify-between gap-3">
          <p className="font-heading text-[15px] font-bold">{page.number ? `Order ${page.number}` : "Payment"}</p>
          <p className="truncate text-[12.5px] font-semibold text-[#5F6A66]">{page.business}</p>
        </div>
        <ul className="mt-3 space-y-1.5 text-[14px] text-[#43504C]">
          {page.items.map((it, i) => (
            <li key={`${it.name}-${i}`} className="flex justify-between gap-3">
              <span className="min-w-0">{it.name}{it.qty > 1 ? ` × ${it.qty}` : ""}</span>
              <span className="shrink-0 tabular-nums">{rupees(it.line_total_paise)}</span>
            </li>
          ))}
        </ul>
        <div className="mt-3 space-y-1 border-t border-[#E6E9E8] pt-3 text-[14px]">
          <div className="flex items-baseline justify-between">
            <span className="font-bold">Total</span>
            <span className="font-heading text-[17px] font-bold tabular-nums">{rupees(page.total_paise)}</span>
          </div>
          {page.paid_paise > 0 && (
            <div className="flex justify-between text-[#43504C]"><span>Paid</span><span className="tabular-nums">{rupees(page.paid_paise)}</span></div>
          )}
          {page.state === "open" && page.amount_paise < page.balance_paise && (
            <div className="flex justify-between font-semibold"><span>To pay now</span><span className="tabular-nums">{rupees(page.amount_paise)}</span></div>
          )}
        </div>
      </section>

      {problem && <p className="mt-4 rounded-xl bg-[#FFF3D6] px-3 py-2 text-[13px] font-semibold text-[#5A3D00]" role="alert">{problem}</p>}

      <div className="mt-6 space-y-2.5">
        {unconfirmed && busy !== "confirming" && (
          <button type="button" onClick={() => void confirm(unconfirmed.order, unconfirmed.payment)}
            className="flex h-12 w-full items-center justify-center gap-2 rounded-xl bg-[#0E5E52] text-[15px] font-bold text-white">
            <RefreshCw size={16} aria-hidden /> Check my payment again
          </button>
        )}
        {page.state === "open" && !unconfirmed && (
          <button type="button" onClick={() => void pay()} disabled={!!busy}
            className="flex h-12 w-full items-center justify-center gap-2 rounded-xl bg-[#0E5E52] text-[15px] font-bold tabular-nums text-white active:bg-[#0B4C42] disabled:opacity-60">
            {busy === "opening" && <Loader2 size={16} className="animate-spin" aria-hidden />}
            {busy === "opening" ? "Opening payment…" : `Pay ${rupees(page.amount_paise)}`}
          </button>
        )}
        {shopBack && (done || page.state === "expired" || page.state === "closed") && (
          <a href={shopBack} className="flex h-12 w-full items-center justify-center gap-2 rounded-xl bg-[#0E5E52] text-[15px] font-bold text-white active:bg-[#0B4C42]">
            <ShoppingBag size={18} aria-hidden /> Back to your order
          </a>
        )}
        {!shopBack && chat && (done || page.state === "expired" || page.state === "closed") && (
          <>
            <a href={chat} rel="noreferrer" onClick={(e) => { e.preventDefault(); backToChat(page.whatsapp ?? ""); }} className="flex h-12 w-full items-center justify-center gap-2 rounded-xl bg-[#0E5E52] text-[15px] font-bold text-white active:bg-[#0B4C42]">
              <MessageCircle size={18} aria-hidden /> Back to WhatsApp
            </a>
            <p className="text-center text-[13px] text-[#5C6B66]">
              Quickest way back: tap ✕ at the top, or your phone&apos;s back button.
            </p>
          </>
        )}
      </div>
      {page.state === "open" && (
        <p className="mt-4 flex items-center justify-center gap-1.5 text-[12px] text-[#7E8784]">
          <Lock size={12} aria-hidden /> Payments are secured by Razorpay
        </p>
      )}
    </div>
  );
}
