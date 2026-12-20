"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import useSWR from "swr";
import { ArrowLeft, Clock3, ImageOff, Loader2, Lock, MapPin, Plus, ShoppingBag } from "lucide-react";
import {
  failureMessage, getAddresses, getQuote, newClientRef, placeOrder, rupees, saveCode, savedCode, shopGone, useShop,
  type NewAddress, type OrderBody, type PaymentChoice, type Quote, type SavedAddress, type ShopApiError,
} from "@/lib/shopApi";
import { AddressForm, emptyAddress, validateAddress, type AddressErrors } from "../_parts/AddressForm";
import { ChargesSummary } from "../_parts/ChargesSummary";
import { QtyStepper } from "../_parts/ProductCard";
import { clearPending, placeFailureAction, readPending, savePending, useCart, type PendingPay } from "../_parts/cartStore";
import { ClosedOrExpired } from "../_parts/ClosedOrExpired";
import { SaleEnds, WasPrice } from "../_parts/Offer";

// Cart and checkout on one page: lines, where to deliver, how to pay, the server's charges, then
// "Pay ₹X" (to the Razorpay link) or "Place COD order".

const NEW = "new";
const NO_PAY_LINK = "We couldn't open the payment. Please try again.";
const AUTO_RETRY_MS = 1500;

export default function ShopCartPage() {
  const { token } = useParams<{ token: string }>();
  const router = useRouter();
  const base = `/shop/${encodeURIComponent(token)}`;
  const { data: shop } = useShop(token);
  const { cart, error: cartError, setLine, saving, reload } = useCart(token);
  const lines = cart?.lines ?? [];
  const print = lines.map((l) => `${l.item_id}:${l.variant_id ?? ""}:${l.qty}`).join("|");

  const [payment, setPayment] = useState<PaymentChoice>("online");
  const [placing, setPlacing] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // Offers: the code applied (from an offer link or typed here), read after mount (localStorage).
  const [code, setCode] = useState("");
  const [codeInput, setCodeInput] = useState("");
  useEffect(() => { const c = savedCode(token); setCode(c); setCodeInput(c); }, [token]);
  function applyCode(next: string) {
    saveCode(token, next);
    setCode(savedCode(token));
    setProblem(null);
  }
  const quoteOpts = { revalidateOnFocus: false, keepPreviousData: true, shouldRetryOnError: false };
  const online = useSWR<Quote, ShopApiError>(lines.length && !saving ? ["shop-quote", token, "online", print, code] : null,
    () => getQuote(token, "online", code || undefined), quoteOpts);
  const codAllowed = !!online.data?.cod_allowed;
  // Only the ways this shop can take money are offered: no "Pay online" when Razorpay isn't set up.
  const onlineAllowed = online.data ? online.data.online_allowed !== false : true;
  const noWayToPay = !!online.data && !onlineAllowed && !codAllowed;
  const cod = useSWR<Quote, ShopApiError>(lines.length && !saving && codAllowed ? ["shop-quote", token, "cod", print, code] : null,
    () => getQuote(token, "cod", code || undefined), quoteOpts);
  const quote = payment === "cod" ? cod.data : online.data;
  const quoteStale = saving || (payment === "cod" ? cod.isValidating : online.isValidating);

  // COD can stop being allowed when the cart changes (the owner's COD limit); a shop without online payment
  // starts on cash on delivery.
  useEffect(() => {
    if (!online.data) return;
    if (payment === "cod" && !online.data.cod_allowed && onlineAllowed) setPayment("online");
    if (payment === "online" && !onlineAllowed && online.data.cod_allowed) setPayment("cod");
  }, [payment, online.data, onlineAllowed]);
  const codError = cod.error;
  useEffect(() => {
    if (codError && payment === "cod" && onlineAllowed) {
      setPayment("online");
      setProblem(failureMessage(codError));
    }
  }, [codError, payment, onlineAllowed]);
  function choose(p: PaymentChoice) {
    setPayment(p);
    setProblem(null); // an error about the other way to pay no longer applies
  }

  const { data: saved, error: savedError } = useSWR<SavedAddress[], ShopApiError>(["shop-addresses", token], () => getAddresses(token), { revalidateOnFocus: false });
  const [choice, setChoice] = useState<string | null>(null); // saved address id, NEW, or null until addresses load
  // No saved addresses (or they couldn't load): the new-address form.
  const chosen = choice ?? (saved?.[0]?.id ?? (saved || savedError ? NEW : null));
  const [address, setAddress] = useState<NewAddress>(() => emptyAddress());
  const [errors, setErrors] = useState<AddressErrors>({});
  const nameFilled = useRef(false);
  useEffect(() => {
    const first = shop?.trust.customer_first_name;
    if (first && !nameFilled.current) {
      nameFilled.current = true;
      setAddress((a) => (a.name ? a : { ...a, name: first }));
    }
  }, [shop?.trust.customer_first_name]);
  const onAddress = useCallback((a: NewAddress) => { setAddress(a); setErrors({}); }, []);

  // One key per checkout attempt: a double tap or a retry after a lost answer makes one order.
  const clientRef = useRef<string | null>(null);
  if (clientRef.current === null) clientRef.current = newClientRef();
  const formRef = useRef<HTMLDivElement>(null);

  // A press whose answer was lost: the order may exist and the server may already have emptied the cart, so
  // the same order (same client_ref, payment and address) is sent again instead of showing an empty cart.
  const pendingBody = useRef<OrderBody | null>(null);
  const autoRetried = useRef(false);
  const retryTimer = useRef<number | null>(null);
  useEffect(() => () => { if (retryTimer.current !== null) window.clearTimeout(retryTimer.current); }, []);
  const [recovering, setRecovering] = useState<{ step: "checking" | "failed"; message?: string; action?: string } | null>(null);
  const [placeGone, setPlaceGone] = useState<"expired" | "closed" | null>(null);
  // An online order made earlier in this browser tab and not paid yet (sessionStorage; read after mount).
  const [waitingOrder, setWaitingOrder] = useState<PendingPay | null>(null);
  useEffect(() => { setWaitingOrder(readPending(token)); }, [token]);

  // Back from Razorpay through the browser's back-forward cache: the page is restored mid-"Opening payment".
  useEffect(() => {
    const onShow = (e: PageTransitionEvent) => {
      if (!e.persisted) return;
      setPlacing(false);
      setWaitingOrder(readPending(token));
      // The order was made before the customer left for the payment page: offer its link again.
      // Only while that order still waits (the order page clears it once paid or cancelled).
      if (pendingBody.current && readPending(token)?.bill_token) setRecovering({ step: "failed", message: "Your order is waiting for payment.", action: "Pay now" });
      else {
        pendingBody.current = null;
        setRecovering(null);
        void reload();
      }
    };
    window.addEventListener("pageshow", onShow);
    return () => window.removeEventListener("pageshow", onShow);
  }, [reload, token]);

  const gone = shopGone(cartError) ?? shopGone(online.error) ?? placeGone;
  if (gone) return <ClosedOrExpired kind={gone} />;

  async function send(body: OrderBody) {
    setPlacing(true);
    try {
      const out = await placeOrder(token, body);
      if (body.code) saveCode(token, ""); // used: the next order starts without it
      if (out.payment === "online") {
        if (out.pay_url) {
          pendingBody.current = body; // coming back without paying resends this same order for its link
          if (quote) savePending(token, { bill_token: out.bill_token, pay_url: out.pay_url, total_paise: quote.total_paise, at: Date.now() });
          window.location.href = out.pay_url; // Razorpay brings the customer back to the order page
          return;
        }
        // Keep the same order key: "Try again" asks for the same order's link.
        pendingBody.current = body;
        setRecovering({ step: "failed", message: NO_PAY_LINK });
        setPlacing(false);
        return;
      }
      pendingBody.current = null;
      void reload();
      router.replace(`${base}/order/${encodeURIComponent(out.bill_token)}`);
    } catch (e) {
      setPlacing(false);
      const action = placeFailureAction(e);
      if (action === "retry") {
        pendingBody.current = body; // never reload here: an emptied cart would hide the order
        if (!autoRetried.current) {
          autoRetried.current = true;
          setRecovering({ step: "checking" });
          retryTimer.current = window.setTimeout(() => { retryTimer.current = null; void send(body); }, AUTO_RETRY_MS);
        } else {
          setRecovering({ step: "failed", message: failureMessage(e) });
        }
        return;
      }
      pendingBody.current = null;
      setRecovering(null);
      if (action === "gone") {
        setPlaceGone(shopGone(e));
        return;
      }
      setProblem(failureMessage(e));
      void reload(); // stock may have changed: show which lines are short
    }
  }

  function retryPending() {
    const body = pendingBody.current;
    if (!body || placing) return;
    setRecovering({ step: "checking" });
    void send(body);
  }

  async function place() {
    if (!quote || placing) return;
    setProblem(null);
    if (lines.some((l) => l.short)) {
      setProblem("Some items have less stock than you picked. Lower the quantity to continue.");
      return;
    }
    let addressBody: { saved_id: string } | NewAddress;
    if (chosen && chosen !== NEW) {
      addressBody = { saved_id: chosen };
    } else if (chosen === NEW) {
      const errs = validateAddress(address);
      setErrors(errs);
      if (Object.keys(errs).length) {
        if (formRef.current) formRef.current.scrollIntoView({ behavior: "smooth", block: "start" });
        else setProblem("Check your delivery address above.");
        return;
      }
      addressBody = address;
    } else {
      setProblem("Add your delivery address.");
      return;
    }
    clearPending(token); // a new order replaces any earlier one waiting for payment
    setWaitingOrder(null);
    // A code goes with the order only while it works; the server checks it again.
    await send({ client_ref: clientRef.current ?? newClientRef(), payment, address: addressBody,
      ...(quote?.coupon?.ok ? { code: quote.coupon.code } : {}) });
  }

  if (recovering) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center px-8 py-24 text-center" aria-live="polite">
        {recovering.step === "checking" ? (
          <>
            <Loader2 size={30} className="animate-spin text-[#0E5E52]" aria-hidden />
            <p className="mt-5 text-[15px] font-semibold">Checking your order…</p>
          </>
        ) : (
          <>
            <p className="max-w-[18rem] text-[15px] font-semibold">{recovering.message}</p>
            <button type="button" onClick={retryPending} disabled={placing}
              className="mt-5 inline-flex h-12 items-center gap-2 rounded-xl bg-[#0E5E52] px-6 text-[15px] font-bold text-white disabled:opacity-60">
              {placing && <Loader2 size={18} className="animate-spin" aria-hidden />} {recovering.action ?? "Try again"}
            </button>
          </>
        )}
      </div>
    );
  }

  if (!cart) {
    return (
      <div className="flex flex-1 items-center justify-center py-24">
        {cartError ? (
          <div className="px-8 text-center">
            <p className="text-[15px] font-semibold">{failureMessage(cartError)}</p>
            <button type="button" onClick={() => reload()} className="mt-4 h-10 rounded-xl border border-[#0E5E52] px-5 text-[14px] font-bold text-[#0E5E52]">Try again</button>
          </div>
        ) : <Loader2 className="animate-spin text-[#7E8784]" aria-label="Loading your cart" />}
      </div>
    );
  }

  if (!lines.length && waitingOrder) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center px-8 py-24 text-center">
        <span className="flex h-16 w-16 items-center justify-center rounded-full bg-[#FFF3D6] text-[#684100]"><Clock3 size={28} strokeWidth={1.75} aria-hidden /></span>
        <p className="mt-5 text-[15px] font-semibold">You have an order waiting for payment</p>
        <div className="mt-6 w-full max-w-[18rem] space-y-2.5">
          <a href={waitingOrder.pay_url} className="flex h-12 w-full items-center justify-center rounded-xl bg-[#0E5E52] text-[15px] font-bold tabular-nums text-white active:bg-[#0B4C42]">
            Pay {rupees(waitingOrder.total_paise)}
          </a>
          <Link href={`${base}/order/${encodeURIComponent(waitingOrder.bill_token)}`} className="flex h-12 w-full items-center justify-center rounded-xl border border-[#D7E0DD] text-[15px] font-bold text-[#13201C] active:bg-[#F7F9F8]">
            See order
          </Link>
        </div>
      </div>
    );
  }

  if (!lines.length) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center px-8 py-24 text-center">
        <span className="flex h-16 w-16 items-center justify-center rounded-full bg-[#E3F1EE] text-[#0E5E52]"><ShoppingBag size={28} strokeWidth={1.75} aria-hidden /></span>
        <p className="mt-5 text-[15px] font-semibold">Your cart is empty.</p>
        <Link href={base} className="mt-5 inline-flex h-11 items-center rounded-xl bg-[#0E5E52] px-6 text-[14px] font-bold text-white">Browse the shop</Link>
      </div>
    );
  }

  const button = payment === "cod" ? "Place COD order" : quote ? `Pay ${rupees(quote.total_paise)}` : "Pay";

  return (
    <div className="pb-36">
      <div className="flex items-center gap-1 px-2 pt-3">
        <Link href={base} aria-label="Back to all products" className="flex h-11 w-11 items-center justify-center rounded-full active:bg-[#F1F4F3]"><ArrowLeft size={19} aria-hidden /></Link>
        <h1 className="font-heading text-[19px] font-bold">Your cart</h1>
      </div>

      <ul className="space-y-2.5 px-4 pt-2">
        {lines.map((l) => (
          <li key={`${l.item_id}:${l.variant_id ?? ""}`} className={`flex gap-3 rounded-2xl border p-2.5 ${l.short ? "border-[#E9B9A9] bg-[#FFF8F5]" : "border-[#E3E7E5]"}`}>
            <Link href={`${base}/p/${encodeURIComponent(l.item_id)}`} className="h-[76px] w-16 shrink-0 overflow-hidden rounded-xl bg-[#F1F4F3]">
              {l.photo_url ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img src={l.photo_url} alt="" loading="lazy" decoding="async" className="h-full w-full object-cover" />
              ) : <span className="flex h-full w-full items-center justify-center text-[#A7B3AF]"><ImageOff size={18} aria-hidden /></span>}
            </Link>
            <div className="flex min-w-0 flex-1 flex-col">
              <p className="line-clamp-2 text-[14px] font-semibold leading-snug">{l.name}</p>
              {l.label && <p className="text-[12.5px] text-[#5F6A66]">{l.label}</p>}
              <div className="mt-auto flex items-end justify-between gap-2 pt-1.5">
                <span className="flex flex-col">
                  <span className="flex items-baseline gap-1.5">
                    <span className="text-[14px] font-bold tabular-nums">{rupees(l.unit_price_paise)}</span>
                    <WasPrice paise={l.was_paise} className="text-[12px]" />
                  </span>
                  <SaleEnds iso={l.sale_ends_at} />
                </span>
                <div className="w-[124px]">
                  <QtyStepper qty={l.qty} label={l.name}
                    onChange={(qty) => { setProblem(null); void setLine(l.item_id, l.variant_id, qty).catch((e) => setProblem(failureMessage(e))); }} />
                </div>
              </div>
              {l.short && <p className="mt-1.5 text-[12.5px] font-semibold text-[#A1321F]">Not enough left. Lower the quantity.</p>}
            </div>
          </li>
        ))}
      </ul>

      <section className="mt-7 px-4" aria-labelledby="deliver-to">
        <h2 id="deliver-to" className="mb-3 text-[11px] font-bold uppercase tracking-[.06em] text-[#5F6A66]">Deliver to</h2>
        {chosen === null ? (
          <div className="h-14 animate-pulse rounded-2xl bg-[#EEF2F1]" />
        ) : (
          <div className="space-y-2" role="radiogroup" aria-label="Delivery address">
            {(saved ?? []).map((a) => (
              <Choice key={a.id} on={chosen === a.id} onClick={() => setChoice(a.id)} icon={<MapPin size={17} aria-hidden />}>
                <span className="font-semibold text-[#13201C]">{[a.name, [a.city, a.pincode].filter(Boolean).join(" ")].filter(Boolean).join(", ")}</span>
                <span className="text-[#0E5E52]"> · Use this address</span>
              </Choice>
            ))}
            {!!saved?.length && (
              <Choice on={chosen === NEW} onClick={() => setChoice(NEW)} icon={<Plus size={17} aria-hidden />}>
                <span className="font-semibold text-[#13201C]">Add a new address</span>
              </Choice>
            )}
            {chosen === NEW && (
              <div ref={formRef} className={`scroll-mt-20 ${saved?.length ? "pt-2" : ""}`}>
                <AddressForm token={token} value={address} onChange={onAddress} errors={errors} />
              </div>
            )}
          </div>
        )}
      </section>

      <section className="mt-7 px-4" aria-labelledby="pay-how">
        <h2 id="pay-how" className="mb-3 text-[11px] font-bold uppercase tracking-[.06em] text-[#5F6A66]">Payment</h2>
        <div className="space-y-2" role="radiogroup" aria-label="How to pay">
          {onlineAllowed && (
            <Choice on={payment === "online"} onClick={() => choose("online")}>
              <span className="font-semibold text-[#13201C]">Pay online</span>
              <span className="block text-[12.5px] text-[#5F6A66]">UPI, cards or net banking</span>
            </Choice>
          )}
          {codAllowed && (
            <Choice on={payment === "cod"} onClick={() => choose("cod")}>
              <span className="flex justify-between gap-2">
                <span className="font-semibold text-[#13201C]">Cash on delivery</span>
                {cod.data?.cod_paise ? <span className="text-[13px] font-medium text-[#5F6A66]">+ {rupees(cod.data.cod_paise)}</span> : null}
              </span>
            </Choice>
          )}
          {noWayToPay && (
            <p className="rounded-xl bg-[#FFF3D6] px-3 py-2.5 text-[13px] font-semibold text-[#5A3D00]">
              This shop can&apos;t take payment for this order right now. Message the shop on WhatsApp to order.
            </p>
          )}
        </div>
      </section>

      <section className="mt-7 px-4" aria-labelledby="coupon-code">
        <h2 id="coupon-code" className="mb-3 text-[11px] font-bold uppercase tracking-[.06em] text-[#5F6A66]">Coupon code</h2>
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); applyCode(codeInput); }}>
          <input value={codeInput} onChange={(e) => setCodeInput(e.target.value.toUpperCase())} maxLength={20}
            placeholder="Enter code" aria-label="Coupon code" autoCapitalize="characters" autoComplete="off"
            className="h-11 min-w-0 flex-1 rounded-xl border border-[#D7E0DD] px-3 text-[14px] font-semibold uppercase tracking-wide focus:border-[#0E5E52] focus:outline-none" />
          {code && codeInput.replace(/\s/g, "") === code ? (
            <button type="button" onClick={() => { setCodeInput(""); applyCode(""); }}
              className="h-11 rounded-xl border border-[#D7E0DD] px-4 text-[14px] font-bold text-[#5F6A66]">Remove</button>
          ) : (
            <button type="submit" disabled={!codeInput.trim()}
              className="h-11 rounded-xl border border-[#0E5E52] px-4 text-[14px] font-bold text-[#0E5E52] disabled:opacity-40">Apply</button>
          )}
        </form>
        {code && quote?.coupon && (
          <p role="status" className={`mt-2 text-[13px] font-semibold ${quote.coupon.ok ? "text-[#0E5E52]" : "text-[#A1321F]"}`}>
            {quote.coupon.message}
          </p>
        )}
      </section>

      <section className="mx-4 mt-7 rounded-2xl bg-[#F7F9F8] p-4" aria-label="Charges">
        {online.error && !online.data ? (
          <div className="text-center">
            <p className="text-[14px] font-semibold">{failureMessage(online.error)}</p>
            <button type="button" onClick={() => online.mutate()} className="mt-3 h-11 rounded-xl border border-[#0E5E52] px-5 text-[14px] font-bold text-[#0E5E52]">Try again</button>
          </div>
        ) : <ChargesSummary quote={quote} stale={quoteStale} />}
      </section>

      <div className="fixed inset-x-0 bottom-0 z-30 mx-auto w-full max-w-md border-t border-[#E6E9E8] bg-white px-3 pt-3 pb-[max(12px,env(safe-area-inset-bottom))]">
        {problem && <p className="mb-2.5 rounded-xl bg-[#FFF3D6] px-3 py-2 text-[13px] font-semibold text-[#5A3D00]" role="alert">{problem}</p>}
        <button type="button" onClick={place} disabled={placing || !quote || quoteStale || noWayToPay}
          className="flex h-12 w-full items-center justify-center gap-2 rounded-xl bg-[#0E5E52] text-[16px] font-bold tabular-nums text-white transition active:bg-[#0B4C42] disabled:opacity-60">
          {placing && <Loader2 size={18} className="animate-spin" aria-hidden />}
          {placing && payment === "online" ? "Opening payment…" : button}
        </button>
        <p className="mt-2 flex items-center justify-center gap-1 text-[11.5px] text-[#5F6A66]"><Lock size={11} aria-hidden /> Secure payment</p>
      </div>
    </div>
  );
}

function Choice({ on, onClick, icon, children }: { on: boolean; onClick: () => void; icon?: React.ReactNode; children: React.ReactNode }) {
  return (
    <button type="button" role="radio" aria-checked={on} onClick={onClick}
      className={`flex w-full items-center gap-3 rounded-2xl border px-3.5 py-3 text-left text-[14px] transition ${on ? "border-[#0E5E52] bg-[#F0F8F6] ring-1 ring-[#0E5E52]" : "border-[#DCE1DF] active:bg-[#F7F9F8]"}`}>
      <span className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-full border-2 ${on ? "border-[#0E5E52]" : "border-[#9AA4A0]"}`}>
        {on && <span className="h-2.5 w-2.5 rounded-full bg-[#0E5E52]" />}
      </span>
      {icon && <span className="shrink-0 text-[#5F6A66]">{icon}</span>}
      <span className="min-w-0 flex-1">{children}</span>
    </button>
  );
}
