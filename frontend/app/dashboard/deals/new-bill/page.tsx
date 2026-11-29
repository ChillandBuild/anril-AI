"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import useSWR from "swr";
import { toast } from "sonner";
import {
  ArrowLeft, Bot, Check, Loader2, Minus, PackageOpen, Pencil, Plus, Search, ShoppingBag, Store, Truck, X,
} from "lucide-react";
import { api, type NewBillItem, type NewBillResult, type NewBillVariant, type SellableBatch } from "@/lib/api";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import { cn } from "@/lib/utils";
import { computeBill } from "../orders/billMath";
import { billPayTotal, isPreviousBalanceRefusal, previousBalanceProblem, previousBalanceText, unpaidHintAction, unpaidHintLine, type PreviousBalance } from "./unpaidHint";
import { prefillSoldBy } from "./prefill";
import { reportSend, rupees } from "../orders/orderUi";
import { ScanBox } from "../../catalog/ScanBox";
import { isConnectionError, newClientRef, queueBill } from "@/lib/offlineBills";
import { WaitingBills } from "./WaitingBills";

type Line = {
  key: string; item: NewBillItem; variant: NewBillVariant | null; qty: number;
  /** Batches & expiry: sellable batches in the order bills take them; batchId = staff's pick (null = first). */
  batches?: SellableBatch[]; batchId?: string | null;
};
type Method = "cash" | "upi" | "card" | "link";

const METHODS: { value: Method; label: string }[] = [
  { value: "cash", label: "Cash" },
  { value: "upi", label: "UPI" },
  { value: "card", label: "Card" },
  { value: "link", label: "Link" },
];

function priceOf(item: NewBillItem, variant: NewBillVariant | null): number {
  return variant?.price_paise ?? item.price_paise ?? 0;
}

/** The line's batch: the one staff picked, else the first the bill would take (same as the backend). */
function batchOf(l: Line): SellableBatch | null {
  if (!l.batches?.length) return null;
  return l.batches.find((b) => b.id === l.batchId) ?? l.batches[0];
}

/** Price with the batch's small discount (backend stock_batches.sale_price). */
function linePrice(l: Line): number {
  const base = priceOf(l.item, l.variant);
  const pct = batchOf(l)?.discount_pct ?? 0;
  return pct ? Math.round((base * (100 - pct)) / 100) : base;
}

function stockOf(item: NewBillItem): number | null {
  if (item.variants.length) return item.variants.reduce((a, v) => a + v.stock, 0);
  return item.stock;
}

function optionsText(item: NewBillItem): string {
  if (item.kind === "service") return "service";
  const sizes = new Set(item.variants.map((v) => v.size).filter(Boolean));
  const colours = new Set(item.variants.map((v) => v.colour).filter(Boolean));
  const parts = [];
  if (sizes.size) parts.push(`${sizes.size} ${sizes.size === 1 ? "size" : "sizes"}`);
  if (colours.size) parts.push(`${colours.size} ${colours.size === 1 ? "colour" : "colours"}`);
  return parts.join(" · ");
}

function rupeesToPaise(text: string): number {
  const n = Number(text.replace(/[^\d.]/g, ""));
  return Number.isFinite(n) ? Math.round(n * 100) : 0;
}

export default function NewBillPage() {
  const { role, permissions } = useAuthRole();
  const canManage = role === "owner" || permissions.includes("deals.manage");
  const { data: options, error } = useSWR("new-bill-options", () => api.orders.billOptions(), { revalidateOnFocus: false });
  const { data: shopRule } = useSWR("orders-advance-rule", () => api.orders.advanceRule(), { revalidateOnFocus: false });
  const { data: advanceOpts } = useSWR("orders-advance-options", () => api.orders.advanceOptions(), { revalidateOnFocus: false });
  const advanceLocked = role !== "owner" && advanceOpts?.staff_can_change === false; // v9.2 screen 155

  const [mode, setMode] = useState<"now" | "later">("now");
  const [group, setGroup] = useState("all");
  const [query, setQuery] = useState("");
  const [picking, setPicking] = useState<NewBillItem | null>(null);
  const [colour, setColour] = useState<string | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const [phone, setPhone] = useState("");
  const [name, setName] = useState("");
  const [known, setKnown] = useState<{ name?: string | null; orders?: number; unpaidOrders?: number; unpaidOrderId?: string | null;
    unpaidBalancePaise?: number; unpaidOrderLabel?: string | null; handledBy?: string | null; spentPaise?: number } | null>(null);
  // P77: an older order's whole balance added to this bill (paid on that order, outside this bill's GST).
  const [previous, setPrevious] = useState<PreviousBalance | null>(null);
  const [lookupTick, setLookupTick] = useState(0); // bumped to look the customer up again (a changed balance)
  const [b2b, setB2b] = useState(false);
  const [gstin, setGstin] = useState("");
  const [business, setBusiness] = useState("");
  const [discountText, setDiscountText] = useState("");
  const [editDiscount, setEditDiscount] = useState(false);
  const [billType, setBillType] = useState<"gst" | "simple">("gst");
  const [soldBy, setSoldBy] = useState<string>("");
  // P72: once staff tap a "Handled by" pill, the chat suggestion never changes it again.
  const soldByTouched = useRef(false);
  const [method, setMethod] = useState<Method>("cash");
  const [advanceText, setAdvanceText] = useState("");
  const [handover, setHandover] = useState<"pickup" | "courier">("pickup");
  const [readyBy, setReadyBy] = useState("");
  const [saving, setSaving] = useState(false);
  const [done, setDone] = useState<NewBillResult | null>(null);
  // v9.2 #74: one "send once" key per bill, kept across retries of the same bill until it is saved or reset.
  const clientRef = useRef<string | null>(null);
  // Phone: the size/colour picker opens below the item grid, so bring it into view.
  const pickerRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (picking && typeof window !== "undefined" && window.innerWidth < 1024) pickerRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [picking]);
  const [waitFor, setWaitFor] = useState<NewBillVariant | null>(null);

  // Who is this number? (so a returning customer's name fills in)
  useEffect(() => {
    const digits = phone.replace(/\D/g, "");
    if (digits.length < 10) {
      setKnown(null);
      return;
    }
    let live = true;  // an answer for a number staff have since changed is dropped (it would suggest the wrong Handled by)
    const t = setTimeout(() => {
      api.orders.findCustomer(phone).then((r) => {
        if (!live) return;
        setKnown(r.found ? { name: r.name, orders: r.orders, unpaidOrders: r.unpaid_orders, unpaidOrderId: r.unpaid_order_id,
          unpaidBalancePaise: r.unpaid_balance_paise ?? 0, unpaidOrderLabel: r.unpaid_order_label ?? null,
          handledBy: r.handled_by ?? null, spentPaise: r.total_spent_paise ?? 0 } : null);
        if (r.found && r.name && !name) setName(r.name);
      }).catch(() => { if (live) setKnown(null); });
    }, 350);
    return () => { live = false; clearTimeout(t); };
    // name is only read to avoid overwriting what was typed
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phone, lookupTick]);

  // P77: an added balance belongs to that customer's order: another number (or a changed balance) takes it off.
  useEffect(() => {
    setPrevious((p) => (p && known?.unpaidOrderId === p.orderId && known?.unpaidBalancePaise === p.paise ? p : null));
  }, [known]);

  // P72: "Handled by" suggested from whoever chatted with this customer (never the AI), until staff pick.
  // Follows the customer: a new number replaces the suggestion, no number clears it.
  const handledBy = known?.handledBy ?? null;
  useEffect(() => {
    if (soldByTouched.current || !options) return;
    setSoldBy(prefillSoldBy("", handledBy, options.team.map((t) => t.id)));
  }, [handledBy, options]);

  const items = useMemo(() => options?.items ?? [], [options]);
  const groups = useMemo(() => {
    const set = new Set<string>();
    items.forEach((i) => { if (i.group) set.add(i.group); });
    const out = Array.from(set).sort();
    if (items.some((i) => i.kind === "service")) out.push("Services");
    return out;
  }, [items]);
  const shown = items.filter((i) => {
    if (group === "Services" && i.kind !== "service") return false;
    if (group !== "all" && group !== "Services" && i.group !== group) return false;
    return !query.trim() || i.name.toLowerCase().includes(query.trim().toLowerCase());
  });

  const includeGst = options?.prices_include_gst ?? true;
  const totals = computeBill(
    lines.map((l) => ({ unit_price_paise: linePrice(l), qty: l.qty, gst_rate: l.item.gst_rate })),
    { discount_paise: rupeesToPaise(discountText), include_gst: includeGst, bill_type: billType },
  );
  // The shop rule's advance (same as backend order_quotes.advance_for); typing another amount is noted on the order.
  // Same as backend order_quotes.order_advance: items with their own rule use it (fixed = per piece,
  // percent = of that line's share of the total); the rest use the shop rule on their share.
  const ruleAdvance = (() => {
    const total = totals.total_paise;
    if (!total) return 0;
    const shopOn = (amount: number) => {
      if (!shopRule || shopRule.kind === "none" || amount <= 0) return 0;
      if (shopRule.min_total_paise && amount < shopRule.min_total_paise) return 0;
      const a = shopRule.kind === "percent" ? Math.round((amount * shopRule.value) / 100) : Math.round(shopRule.value * 100);
      return Math.min(a, amount);
    };
    if (!lines.some((l) => l.item.advance_rule)) return shopOn(total);
    const subtotal = lines.reduce((n, l) => n + linePrice(l) * l.qty, 0) || 1;
    const share = (l: Line) => Math.round((total * linePrice(l) * l.qty) / subtotal);
    let adv = shopOn(lines.filter((l) => !l.item.advance_rule).reduce((n, l) => n + share(l), 0));
    for (const l of lines) {
      const r = l.item.advance_rule;
      if (!r || r.kind === "none") continue;
      const part = share(l);
      const ask = r.kind === "percent" ? Math.round((part * r.value) / 100) : Math.round(r.value * 100) * l.qty;
      adv += Math.max(0, Math.min(ask, part));
    }
    return Math.max(0, Math.min(adv, total));
  })();
  const advance = mode === "later" ? Math.min(advanceText.trim() ? rupeesToPaise(advanceText) : ruleAdvance, totals.total_paise) : totals.total_paise;
  const hasPhone = phone.replace(/\D/g, "").length >= 10;
  // P77: the old balance is only taken with money in hand now (not Deliver later, not a pay link).
  const previousOn = previous && mode === "now" && method !== "link" ? previous : null;
  const payNow = billPayTotal(totals.total_paise, previousOn);
  const gstRate = (() => {
    const rates = new Set(lines.map((l) => l.item.gst_rate || 0).filter(Boolean));
    return rates.size === 1 ? Array.from(rates)[0] : null;
  })();

  function addLine(item: NewBillItem, variant: NewBillVariant | null) {
    const key = item.id + (variant?.id ?? "");
    setLines((cur) => {
      const found = cur.find((l) => l.key === key);
      if (found) return cur.map((l) => (l.key === key ? { ...l, qty: l.qty + 1 } : l));
      return [...cur, { key, item, variant, qty: 1 }];
    });
    if (item.tracks_batches) {
      api.catalog.itemBatches(item.id, variant?.id ?? null)
        .then((res) => setLines((cur) => cur.map((l) => (l.key === key ? { ...l, batches: res.data } : l))))
        .catch(() => { /* the bill still picks the first-expiring batch by itself */ });
    }
  }

  function tapItem(item: NewBillItem) {
    if (item.variants.length) {
      setPicking(item);
      setColour(item.variants.find((v) => v.colour)?.colour ?? null);
      setWaitFor(null);
      return;
    }
    if (item.price_paise == null) {
      toast.error(`${item.name} has no price yet. Add one in Catalogue.`);
      return;
    }
    addLine(item, null);
  }

  function changeQty(key: string, delta: number) {
    setLines((cur) => cur.flatMap((l) => (l.key !== key ? [l] : l.qty + delta <= 0 ? [] : [{ ...l, qty: l.qty + delta }])));
  }

  function reset() {
    setLines([]); setPhone(""); setName(""); setKnown(null); setB2b(false); setGstin(""); setBusiness("");
    setDiscountText(""); setEditDiscount(false); setBillType("gst"); setMethod("cash"); setAdvanceText("");
    setHandover("pickup"); setReadyBy(""); setDone(null); setPicking(null); setPrevious(null);
    clientRef.current = null;
    if (!soldBy) soldByTouched.current = false;  // a pick carries to the next bill; an empty one lets the suggestion fill again
  }

  async function save() {
    if (!lines.length) {
      toast.error("Add at least one item");
      return;
    }
    if (method === "link" && !hasPhone) {
      toast.error("A payment link needs their phone number");
      return;
    }
    if (b2b && !/^[0-9]{2}[A-Z0-9]{13}$/.test(gstin.trim().toUpperCase())) {
      toast.error("Check the GSTIN: 15 letters and numbers");
      return;
    }
    setSaving(true);
    clientRef.current ??= newClientRef();
    const body = {
        client_ref: clientRef.current,
        mode,
        phone: hasPhone ? phone : undefined,
        name: name.trim() || undefined,
        items: lines.map((l) => ({ catalog_item_id: l.item.id, variant_id: l.variant?.id ?? null, qty: l.qty, batch_id: l.batchId ?? null })),
        discount_paise: totals.discount_paise,
        bill_type: billType,
        gstin: b2b ? gstin.trim().toUpperCase() : undefined,
        business: b2b ? business.trim() || undefined : undefined,
        sold_by: soldBy && soldBy !== "ai" ? soldBy : null,
        sold_by_ai: soldBy === "ai",
        method,
        advance_paise: mode === "later" ? advance : undefined,
        handover: mode === "later" ? handover : undefined,
        ready_by: mode === "later" && readyBy ? readyBy : undefined,
        settle_order_id: previousOn ? previousOn.orderId : undefined,
        settle_paise: previousOn ? previousOn.paise : undefined,
    };
    try {
      const out = await api.orders.createBill(body);
      clientRef.current = null;
      setDone(out);
      reportSend(out.order.id, method === "link" ? "pay_link" : "bill", out.message);
      if (out.stock_short.length) {
        toast.message(`Sold more than the shelf shows: ${out.stock_short.map((s) => `${s.name} (${s.available} left)`).join(", ")}. Check the stock.`);
      }
    } catch (e) {
      if (isConnectionError(e) && method !== "link") {
        // No internet: keep the bill on this device; it goes out (once) when the connection is back.
        queueBill({ client_ref: body.client_ref, body, made_at: new Date().toISOString(),
                    label: `${name.trim() || "Walk-in"} · ${rupees(payNow)}` });
        toast.message("No internet. The bill is saved on this device and goes out when you're back online.");
        reset();
      } else if (isConnectionError(e)) {
        toast.error("A payment link needs the internet. Take cash, UPI or card, or try again when you're back online.");
      } else {
        const msg = e instanceof Error ? e.message : "Couldn't save the bill";
        if (previousOn && isPreviousBalanceRefusal(msg)) {
          // P77: the old balance changed or was paid: take the row off and fetch the customer again,
          // so "Add to this bill" offers what is really left.
          setPrevious(null);
          setLookupTick((n) => n + 1);
        }
        toast.error(msg);
      }
    } finally {
      setSaving(false);
    }
  }

  async function addToWaitlist(variant: NewBillVariant) {
    if (!picking) return;
    if (!hasPhone) {
      toast.error("Type their phone number on the right first");
      return;
    }
    try {
      await api.orders.waitlist({ catalog_item_id: picking.id, variant_id: variant.id, phone, name: name.trim() || undefined });
      toast.success(`Saved. ${name.trim() || "They"} will be on the list for ${picking.name} ${variant.label}.`);
      setWaitFor(null);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Couldn't save it");
    }
  }

  if (!canManage) {
    return <p className="py-20 text-center text-sm text-on-surface-muted">You need Deals manage access to make bills.</p>;
  }

  if (done) {
    const o = done.order;
    return (
      <div className="mx-auto max-w-lg py-10">
        <div className="rounded-3xl border border-[#e2e8f0] bg-white p-6 text-center shadow-sm">
          <span className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-emerald-50 text-emerald-600"><Check size={24} strokeWidth={3} /></span>
          <h1 className="mt-3 font-display text-xl font-bold text-[#0A1528]">Bill saved · {rupees(o.total_paise)}</h1>
          <p className="mt-1 text-sm text-on-surface-muted">
            {o.invoice_number ? `Bill ${o.invoice_number}` : `Order ${o.label}`}
            {o.payment === "paid" ? " · paid" : o.payment === "advance" ? ` · ${rupees(o.balance_paise)} left to pay` : " · waiting for payment"}
          </p>
          {done.previous_balance && done.previous_balance.status !== "failed" && (
            <p className="mt-2 text-sm font-semibold text-emerald-700">
              Previous balance of {done.previous_balance.order_label} · {rupees(done.previous_balance.paise)} paid
            </p>
          )}
          {done.previous_balance && previousBalanceProblem(done.previous_balance) && (
            <div role="alert" className="mt-3 rounded-xl border border-amber-300 bg-amber-50 p-3 text-left text-xs text-amber-900">
              <p className="font-bold">{previousBalanceProblem(done.previous_balance)}</p>
              {done.previous_balance.order_label && (
                <Link href={`/dashboard/deals/orders/${done.previous_balance.order_id}`} className="mt-1 inline-block font-bold underline">
                  Open {done.previous_balance.order_label}
                </Link>
              )}
            </div>
          )}
          {done.message?.sent && <p className="mt-3 text-xs font-bold text-emerald-700">Sent to {o.customer_full.name || "them"} on WhatsApp</p>}
          {done.message && !done.message.sent && done.message.share_url && (
            <a href={done.message.share_url} target="_blank" rel="noopener noreferrer"
              onClick={() => api.orders.shared(o.id, method === "link" ? "pay_link" : "bill", done.message!.text).catch(() => {})}
              className="mt-4 inline-flex items-center gap-2 rounded-xl bg-primary px-4 py-2.5 font-label text-sm font-bold text-white shadow-sm hover:opacity-90">
              Share on WhatsApp
            </a>
          )}
          <div className="mt-6 flex justify-center gap-2">
            <Link href={`/dashboard/deals/orders/${o.id}`} className="rounded-xl border border-[#e2e8f0] px-4 py-2 font-label text-sm font-bold text-[#334155]">Open order</Link>
            <button type="button" onClick={reset} className="rounded-xl bg-primary px-4 py-2 font-label text-sm font-bold text-white">＋ Next bill</button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4 md:-mt-3">
      <div className="flex flex-wrap items-center gap-2 max-md:hidden">
        <Link href="/dashboard/deals" className="inline-flex items-center gap-1.5 rounded-xl border border-[#e2e8f0] bg-white px-3 py-2 font-label text-xs font-bold text-[#334155] shadow-sm hover:border-slate-300">
          <ArrowLeft size={14} /> Orders
        </Link>
      </div>
      <WaitingBills />
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_400px]">
        {/* ── left: items ─────────────────────────────────── */}
        <div className="min-w-0 space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex rounded-xl border border-[#e2e8f0] bg-white p-1 shadow-sm" role="group" aria-label="Taking it now or later">
              {([["now", "Taking it now", ShoppingBag], ["later", "Deliver later", Truck]] as const).map(([value, label, Icon]) => (
                <button key={value} type="button" onClick={() => setMode(value)} aria-pressed={mode === value}
                  className={cn("inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-label text-xs font-bold transition-colors",
                    mode === value ? "bg-primary text-white" : "text-[#475569] hover:text-[#0A1528]")}>
                  <Icon size={13} /> {label}
                </button>
              ))}
            </div>
            <div className="flex min-w-0 flex-wrap gap-1.5">
              {["all", ...groups].map((g) => (
                <button key={g} type="button" onClick={() => setGroup(g)} aria-pressed={group === g}
                  className={cn("rounded-full border px-3 py-1.5 font-label text-xs font-bold",
                    group === g ? "border-primary bg-primary-50 text-primary-800" : "border-[#e2e8f0] bg-white text-[#334155]")}>
                  {g === "all" ? "All" : g}
                </button>
              ))}
            </div>
            <label className="relative ml-auto w-full sm:w-52">
              <Search size={14} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#64748b]" />
              <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Find an item" type="search" aria-label="Find an item"
                className="h-9 w-full rounded-xl border border-[#e2e8f0] bg-white pl-9 pr-3 text-xs focus:outline-none focus:ring-2 focus:ring-primary-200" />
            </label>
          </div>
          <ScanBox className="mt-2" placeholder="Scan a barcode to add it (USB scanner or camera)" onFound={(found) => {
            const item = items.find((i) => i.id === found.catalog_item_id);
            const variant = item?.variants.find((v) => v.id === found.variant_id) ?? null;
            if (!item) { toast.error(`${found.name} isn't ready to sell. Tick Ready to sell on the item.`); return; }
            if (found.variant_id && !variant) { toast.error("That size or colour isn't on the item any more."); return; }
            if (!variant && item.price_paise == null) { toast.error(`${item.name} has no price yet. Add one in Catalogue.`); return; }
            addLine(item, variant);
            toast.success(`Added ${item.name}${variant ? ` · ${variant.label}` : ""}`);
          }} />

          {error ? (
            <p className="rounded-2xl border border-[#e2e8f0] bg-white p-8 text-center text-sm text-on-surface-muted">Couldn&apos;t load your items. Refresh to try again.</p>
          ) : !options ? (
            <div className="flex min-h-[200px] items-center justify-center"><Loader2 className="animate-spin text-primary" /></div>
          ) : items.length === 0 ? (
            <div className="rounded-2xl border border-[#e2e8f0] bg-white p-10 text-center">
              <PackageOpen size={26} className="mx-auto text-primary-300" />
              <p className="mt-2 text-sm font-bold text-[#0A1528]">No items to sell yet</p>
              <p className="mt-1 text-xs text-on-surface-muted">Add what you sell in Catalogue (status Ready), then bill it here.</p>
              <Link href="/dashboard/catalog" className="mt-3 inline-block text-xs font-bold text-primary-700">Open Catalogue</Link>
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-3">
              {shown.map((item) => {
                const stock = stockOf(item);
                const inCart = lines.filter((l) => l.item.id === item.id).reduce((a, l) => a + l.qty, 0);
                return (
                  <button key={item.id} type="button" onClick={() => tapItem(item)}
                    className={cn("flex flex-col gap-0.5 rounded-2xl border bg-white p-2.5 text-left shadow-sm transition-all md:gap-1 md:p-3.5 hover:-translate-y-px hover:shadow",
                      picking?.id === item.id ? "border-primary ring-2 ring-primary/15" : "border-[#e2e8f0]")}>
                    <span className="flex items-start justify-between gap-2">
                      <span className="font-label text-sm font-bold text-[#0A1528]">{item.name}</span>
                      {inCart > 0 && <span className="rounded-full bg-primary px-1.5 font-label text-[10px] font-bold text-white">{inCart}</span>}
                    </span>
                    {optionsText(item) && <span className="text-[11px] text-on-surface-muted">{optionsText(item)}</span>}
                    <span className="flex items-end justify-between md:mt-1">
                      <span className="font-display text-base font-bold tabular-nums text-[#0A1528]">{item.price_paise != null ? rupees(item.price_paise) : "No price"}</span>
                      {stock != null && item.kind !== "service" && (
                        <span className={cn("text-[11px] font-semibold", stock === 0 ? "text-rose-600" : stock <= 2 ? "text-amber-700" : "text-on-surface-muted")}>
                          {stock === 0 ? "out of stock" : `${stock} in stock`}
                        </span>
                      )}
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          {picking && (
            <div ref={pickerRef} className="rounded-2xl border-2 border-primary bg-white p-4 shadow-lg">
              <div className="flex items-start justify-between">
                <h2 className="font-label text-sm font-bold text-[#0A1528]">{picking.name} · pick {picking.variants.some((v) => v.colour) ? "colour and size" : "size"}</h2>
                <button type="button" onClick={() => setPicking(null)} aria-label="Close" className="text-[#94a3b8] hover:text-[#0A1528]"><X size={16} /></button>
              </div>
              <div className="mt-3 flex flex-wrap gap-6">
                {picking.variants.some((v) => v.colour) && (
                  <div>
                    <p className="mb-1.5 font-label text-[10px] font-bold uppercase tracking-wider text-on-surface-muted">Colour</p>
                    <div className="flex flex-wrap gap-1.5">
                      {Array.from(new Set(picking.variants.map((v) => v.colour).filter(Boolean) as string[])).map((c) => (
                        <button key={c} type="button" onClick={() => { setColour(c); setWaitFor(null); }} aria-pressed={colour === c}
                          className={cn("rounded-full border px-3 py-1.5 font-label text-xs font-bold",
                            colour === c ? "border-primary bg-primary-50 text-primary-800" : "border-[#e2e8f0] text-[#334155]")}>
                          {c}
                        </button>
                      ))}
                    </div>
                  </div>
                )}
                <div>
                  <p className="mb-1.5 font-label text-[10px] font-bold uppercase tracking-wider text-on-surface-muted">{picking.variants.some((v) => v.size) ? "Size (stock)" : "Stock"}</p>
                  <div className="flex flex-wrap gap-1.5">
                    {picking.variants.filter((v) => !colour || v.colour === colour).map((v) => (
                      <button key={v.id} type="button"
                        onClick={() => (v.stock <= 0 ? setWaitFor(v) : (addLine(picking, v), toast.success(`${picking.name} ${v.label} added`)))}
                        className={cn("rounded-full border px-3 py-1.5 font-label text-xs font-bold tabular-nums",
                          v.stock <= 0 ? "border-dashed border-[#e2e8f0] text-[#94a3b8] line-through"
                            : v.stock === 1 ? "border-amber-300 bg-amber-50 text-amber-800" : "border-[#e2e8f0] text-[#334155] hover:border-primary")}>
                        {(v.size ?? v.colour ?? "").toString()} · {v.stock}
                      </button>
                    ))}
                  </div>
                </div>
              </div>
              {(() => {
                const list = picking.variants.filter((v) => !colour || v.colour === colour);
                const last = list.filter((v) => v.stock === 1).map((v) => v.label);
                const out = list.filter((v) => v.stock <= 0).map((v) => v.size ?? v.label);
                if (!last.length && !out.length) return null;
                return (
                  <p className="mt-3 text-xs text-amber-800">
                    {last.length ? `${last.join(", ")} is the last piece. ` : ""}
                    {out.length ? `${out.join(", ")} is out: tap it to put the customer on the "tell me when back" list.` : ""}
                  </p>
                );
              })()}
              {waitFor && (
                <div className="mt-3 flex flex-wrap items-center gap-2 rounded-xl bg-[#f8fafc] p-3 text-xs">
                  <span className="text-[#334155]">Tell {name.trim() || "this customer"} when <b>{picking.name} {waitFor.label}</b> is back?</span>
                  <button type="button" onClick={() => addToWaitlist(waitFor)} className="rounded-lg bg-primary px-3 py-1.5 font-bold text-white">Yes, save</button>
                  <button type="button" onClick={() => setWaitFor(null)} className="font-bold text-on-surface-muted">No</button>
                </div>
              )}
            </div>
          )}
        </div>

        {/* ── right: the bill ─────────────────────────────── */}
        <aside id="the-bill" className="h-fit scroll-mt-4 rounded-2xl border border-[#e2e8f0] bg-white p-4 shadow-sm lg:sticky lg:top-4">
          <label className="block">
            <span className="font-label text-xs font-bold text-[#0A1528]">Customer phone</span>
            <input value={phone} onChange={(e) => setPhone(e.target.value)} inputMode="tel" placeholder="98400 12345 (leave empty for walk-in)"
              className="mt-1 h-10 w-full rounded-xl border border-[#e2e8f0] px-3 text-sm focus:outline-none focus:ring-2 focus:ring-primary-200" />
          </label>
          {(hasPhone || name) && (
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Name" aria-label="Customer name"
              className="mt-2 h-9 w-full rounded-xl border border-[#e2e8f0] px-3 text-sm focus:outline-none focus:ring-2 focus:ring-primary-200" />
          )}
          {known && <p className="mt-1 text-[11px] text-emerald-700">Returning customer{known.orders ? ` · ${known.orders} ${known.orders === 1 ? "order" : "orders"} before` : ""}{known.spentPaise ? ` · ${rupees(known.spentPaise)} spent` : ""}</p>}
          {known?.unpaidOrderId && (known.unpaidOrders ?? 0) > 0 && (
            <p className="mt-1 text-[11px] text-amber-700">
              {unpaidHintLine(known.unpaidOrders ?? 1, known.unpaidBalancePaise)} ·{" "}
              {unpaidHintAction(known.unpaidOrders ?? 1, known.unpaidBalancePaise) === "add" ? (
                previous ? <span className="font-bold">Added to this bill</span> : (
                  <button type="button" className="font-bold underline"
                    onClick={() => setPrevious({ orderId: known.unpaidOrderId!, label: known.unpaidOrderLabel || "", paise: known.unpaidBalancePaise ?? 0 })}>
                    Add to this bill
                  </button>
                )
              ) : (
                <Link href={`/dashboard/deals/orders/${known.unpaidOrderId}`} className="font-bold underline">{(known.unpaidOrders ?? 1) === 1 ? "Open it" : "Open the latest"}</Link>
              )}
            </p>
          )}

          <label className="mt-3 flex cursor-pointer items-center gap-2 text-xs">
            <input type="checkbox" checked={b2b} onChange={(e) => setB2b(e.target.checked)} className="h-4 w-4 accent-[var(--primary)]" />
            <span className="font-bold text-[#0A1528]">Business customer (B2B)</span>
            <span className="text-on-surface-muted">· their GSTIN, for input credit</span>
          </label>
          {b2b && (
            <div className="mt-2 grid grid-cols-2 gap-2">
              <input value={gstin} onChange={(e) => setGstin(e.target.value.toUpperCase())} maxLength={15} placeholder="GSTIN" aria-label="GSTIN"
                className="h-9 rounded-xl border border-[#e2e8f0] px-3 text-xs uppercase focus:outline-none focus:ring-2 focus:ring-primary-200" />
              <input value={business} onChange={(e) => setBusiness(e.target.value)} placeholder="Business name" aria-label="Business name"
                className="h-9 rounded-xl border border-[#e2e8f0] px-3 text-xs focus:outline-none focus:ring-2 focus:ring-primary-200" />
            </div>
          )}

          <div className="mt-4 border-t border-[#eef2f6] pt-3">
            {lines.length === 0 ? (
              <p className="py-4 text-center text-xs text-on-surface-muted">Tap an item to add it.</p>
            ) : (
              <ul className="space-y-2">
                {lines.map((l) => (
                  <li key={l.key} className="flex items-center gap-2">
                    <span className="min-w-0 flex-1">
                      <span className="block truncate font-label text-[13px] font-bold text-[#0A1528]">
                        {l.item.name}{l.variant ? ` · ${l.variant.label}` : ""}
                      </span>
                      {l.item.tracks_batches && (l.batches?.length ? (
                        <select value={batchOf(l)?.id ?? ""} aria-label={`Batch of ${l.item.name}`}
                          onChange={(e) => setLines((cur) => cur.map((x) => (x.key === l.key ? { ...x, batchId: e.target.value } : x)))}
                          className="mt-0.5 max-w-full truncate rounded border border-[#e2e8f0] bg-white px-1 py-0.5 text-[11px] text-[#475569]">
                          {l.batches.map((b, i) => (
                            <option key={b.id} value={b.id}>
                              {b.label} · {b.quantity} left{b.discount_pct ? ` · ${b.discount_pct}% off` : ""}{i === 0 && !l.batchId ? " (first)" : ""}
                            </option>
                          ))}
                        </select>
                      ) : l.batches ? (
                        <span className="block text-[11px] text-rose-600">No batch that can be sold (expired or none left)</span>
                      ) : null)}
                    </span>
                    <span className="flex items-center rounded-lg border border-[#e2e8f0]">
                      <button type="button" onClick={() => changeQty(l.key, -1)} aria-label="One less" className="flex h-8 w-8 items-center justify-center text-[#475569]"><Minus size={14} /></button>
                      <span className="w-6 text-center text-xs font-bold tabular-nums">{l.qty}</span>
                      <button type="button" onClick={() => changeQty(l.key, 1)} aria-label="One more" className="flex h-8 w-8 items-center justify-center text-[#475569]"><Plus size={14} /></button>
                    </span>
                    <span className="w-20 text-right text-sm font-bold tabular-nums">{rupees(linePrice(l) * l.qty)}</span>
                  </li>
                ))}
              </ul>
            )}
            <div className="mt-3 space-y-1 text-xs text-on-surface-muted">
              <div className="flex items-center justify-between">
                <button type="button" onClick={() => setEditDiscount((v) => !v)} className="inline-flex items-center gap-1 hover:text-[#0A1528]">Discount <Pencil size={11} /></button>
                {editDiscount ? (
                  <input value={discountText} onChange={(e) => setDiscountText(e.target.value.replace(/[^\d.]/g, ""))} inputMode="decimal" autoFocus placeholder="₹0" aria-label="Discount"
                    className="h-7 w-24 rounded-lg border border-[#e2e8f0] px-2 text-right text-xs tabular-nums focus:outline-none focus:ring-2 focus:ring-primary-200" />
                ) : <span className="tabular-nums">{totals.discount_paise ? `− ${rupees(totals.discount_paise)}` : "₹0"}</span>}
              </div>
              {billType === "gst" && totals.gst_paise > 0 && (
                <div className="flex justify-between">
                  <span>{includeGst ? "GST inside price" : "GST"}{gstRate ? ` (CGST + SGST ${gstRate / 2}%)` : ""}</span>
                  <span className="tabular-nums">{rupees(totals.gst_paise)}</span>
                </div>
              )}
            </div>
            <div className="mt-2 flex items-baseline justify-between">
              <span className="font-display text-lg font-bold text-[#0A1528]">Total</span>
              <span className="font-display text-2xl font-extrabold tabular-nums text-[#0A1528]">{rupees(totals.total_paise)}</span>
            </div>
            {previous && (
              <>
                <div className={cn("mt-2 flex items-center gap-2 rounded-xl border px-3 py-2",
                  previousOn ? "border-amber-200 bg-amber-50" : "border-dashed border-[#e2e8f0] bg-[#f8fafc] opacity-70")}>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-label text-[13px] font-bold text-[#0A1528]">{previousBalanceText(previous)}</span>
                    <span className="block text-[11px] text-on-surface-muted">
                      {previousOn ? "No GST on this bill." : "Only when they pay now"}
                    </span>
                  </span>
                  <button type="button" onClick={() => setPrevious(null)} aria-label="Take the previous balance off this bill"
                    className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-[#64748b] hover:bg-white hover:text-[#0A1528]">
                    <X size={15} />
                  </button>
                </div>
                {previousOn && (
                  <div className="mt-2 flex items-baseline justify-between border-t border-[#eef2f6] pt-2">
                    <span className="font-display text-base font-bold text-[#0A1528]">To pay now</span>
                    <span className="font-display text-2xl font-extrabold tabular-nums text-[#0A1528]">{rupees(payNow)}</span>
                  </div>
                )}
              </>
            )}
          </div>

          <div className="mt-3 grid grid-cols-2 gap-2" role="group" aria-label="Bill type">
            {(["gst", "simple"] as const).map((t) => (
              <button key={t} type="button" onClick={() => setBillType(t)} aria-pressed={billType === t}
                className={cn("rounded-xl border py-2 font-label text-xs font-bold",
                  billType === t ? "border-primary bg-primary-50 text-primary-800" : "border-[#e2e8f0] text-[#334155]")}>
                {t === "gst" ? "GST bill" : "Simple bill"}
              </button>
            ))}
          </div>
          {billType === "gst" && options && !options.gstin_set && (
            <p className="mt-1 text-[11px] text-amber-800">Your GSTIN isn&apos;t set, so the bill prints without it. Add it in Settings › Business details.</p>
          )}

          {options && (options.team.length > 0) && (
            <div className="mt-3">
              <p className="mb-1.5 font-label text-xs font-bold text-[#0A1528]">Handled by</p>
              <div className="flex flex-wrap gap-1.5">
                {[...options.team.map((t) => ({ id: t.id, label: t.name })), { id: "ai", label: "AI agent" }].map((t) => (
                  <button key={t.id} type="button" onClick={() => { soldByTouched.current = true; setSoldBy(soldBy === t.id ? "" : t.id); }} aria-pressed={soldBy === t.id}
                    className={cn("inline-flex items-center gap-1 rounded-full border px-3 py-1 font-label text-xs font-bold",
                      soldBy === t.id ? "border-primary bg-primary-50 text-primary-800" : "border-[#e2e8f0] text-[#334155]")}>
                    {t.id === "ai" && <Bot size={12} />} {t.label}
                  </button>
                ))}
              </div>
            </div>
          )}

          {mode === "later" && (
            <div className="mt-3 space-y-2 rounded-xl bg-[#f8fafc] p-3">
              <div className="flex gap-1.5" role="group" aria-label="How it reaches them">
                {([["pickup", "Pickup from shop", Store], ["courier", "Courier", Truck]] as const).map(([value, label, Icon]) => (
                  <button key={value} type="button" onClick={() => setHandover(value)} aria-pressed={handover === value}
                    className={cn("inline-flex flex-1 items-center justify-center gap-1 rounded-lg border py-1.5 font-label text-xs font-bold",
                      handover === value ? "border-primary bg-white text-primary-800" : "border-[#e2e8f0] text-[#475569]")}>
                    <Icon size={12} /> {label}
                  </button>
                ))}
              </div>
              <div className="grid grid-cols-2 gap-2">
                <label className="text-[11px] font-bold text-[#334155]">Advance now
                  <input value={advanceText} onChange={(e) => setAdvanceText(e.target.value.replace(/[^\d.]/g, ""))} inputMode="decimal"
                    placeholder={ruleAdvance ? `₹${ruleAdvance / 100} (shop rule)` : "₹0"} disabled={advanceLocked}
                    title={advanceLocked ? "The owner set one advance rule for every order" : undefined}
                    className="mt-1 h-9 w-full rounded-lg border border-[#e2e8f0] bg-white px-2 text-sm tabular-nums focus:outline-none focus:ring-2 focus:ring-primary-200 disabled:bg-[#f1f5f9] disabled:text-[#64748b]" />
                </label>
                <label className="text-[11px] font-bold text-[#334155]">Ready by
                  <input type="date" value={readyBy} onChange={(e) => setReadyBy(e.target.value)}
                    className="mt-1 h-9 w-full rounded-lg border border-[#e2e8f0] bg-white px-2 text-xs focus:outline-none focus:ring-2 focus:ring-primary-200" />
                </label>
              </div>
              {totals.total_paise > 0 && <p className="text-[11px] text-on-surface-muted">Advance {rupees(advance)}{!advanceText.trim() && ruleAdvance ? " (shop rule)" : advanceText.trim() && ruleAdvance && advance !== ruleAdvance ? ` · shop rule says ${rupees(ruleAdvance)}, the change is noted` : ""} · balance {rupees(totals.total_paise - advance)} when ready.</p>}
            </div>
          )}

          <div className="mt-3 grid grid-cols-4 gap-1.5" role="group" aria-label="How they pay">
            {METHODS.map((m) => (
              <button key={m.value} type="button" onClick={() => setMethod(m.value)} aria-pressed={method === m.value}
                disabled={m.value === "link" && !hasPhone} title={m.value === "link" && !hasPhone ? "Needs their phone number" : undefined}
                className={cn("rounded-xl border py-2 font-label text-xs font-bold disabled:opacity-40",
                  method === m.value ? "border-primary bg-primary-50 text-primary-800" : "border-[#e2e8f0] text-[#334155]")}>
                {m.label}
              </button>
            ))}
          </div>

          <button type="button" onClick={save} disabled={saving || !lines.length}
            className="mt-4 inline-flex w-full items-center justify-center gap-2 rounded-xl bg-primary px-4 py-3 font-label text-sm font-bold text-white shadow-sm hover:bg-primary/90 disabled:opacity-50">
            {saving && <Loader2 size={15} className="animate-spin" />}
            {method === "link" ? `Send pay link · ${rupees(advance || totals.total_paise)}` : hasPhone ? "Save bill · send on WhatsApp" : "Save bill"}
          </button>
          <p className="mt-2 text-center text-[11px] text-on-surface-muted">
            {hasPhone ? "The bill goes to them on WhatsApp." : "No number? It saves as a walk-in sale. Money and stock still count."}
          </p>
        </aside>
      </div>
      {/* Phones: the bill is below the items, so keep the total in reach. */}
      {lines.length > 0 && (
        <a href="#the-bill"
          className="fixed inset-x-4 bottom-[calc(var(--mobile-nav-h)+env(safe-area-inset-bottom,0px)+0.5rem)] z-30 flex items-center justify-between rounded-2xl bg-primary px-4 py-3 font-label text-sm font-bold text-white shadow-xl lg:hidden">
          <span>{lines.reduce((a, l) => a + l.qty, 0)} {lines.reduce((a, l) => a + l.qty, 0) === 1 ? "item" : "items"} · {rupees(payNow)}</span>
          <span>Go to bill ↓</span>
        </a>
      )}
    </div>
  );
}
