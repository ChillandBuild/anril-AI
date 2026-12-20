"use client";

import { useMemo, useState } from "react";
import useSWR from "swr";
import { AlertTriangle, Loader2, Pencil, Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { offersApi, type Coupon, type Sale } from "@/lib/offersApi";
import { cn, formatDate } from "@/lib/utils";
import { SegmentedControl } from "@/components/ui/SegmentedControl";
import { ItemChecklist, type ItemOption } from "@/components/ItemChecklist";
import { BTN_PRIMARY, BTN_SECONDARY, INPUT_CLS } from "../../bookings/bookingsUi";
import {
  couponBody, couponDraftFrom, couponWords, firstCouponProblem, firstSaleProblem, newCouponDraft, newSaleDraft, saleBody,
  saleDraftFrom, type CouponDraft, type SaleDraft,
} from "./offersLogic";

/* Catalogue > Offers (docs/plans/offers.md E): a sale takes one % off picked items for a time; a coupon code
 * takes % or ₹ off at checkout, in chat or through an offer link. A code applies on top of the sale price. */

function status(o: { enabled: boolean; live: boolean; starts_at: string; ends_at: string }) {
  if (!o.enabled) return { label: "Off", cls: "bg-slate-100 text-ink-muted" };
  if (o.live) return { label: "On now", cls: "bg-emerald-50 text-emerald-700" };
  if (new Date(o.ends_at) <= new Date()) return { label: "Ended", cls: "bg-slate-100 text-ink-muted" };
  return { label: `Starts ${formatDate(o.starts_at, { short: true })}`, cls: "bg-amber-50 text-amber-800" };
}

function when(o: { starts_at: string; ends_at: string }) {
  return `${formatDate(o.starts_at, { short: true })} – ${formatDate(o.ends_at, { short: true })}`;
}

function Badge({ label, cls }: { label: string; cls: string }) {
  return <span className={cn("rounded-full px-2 py-0.5 text-[11px] font-semibold", cls)}>{label}</span>;
}

function Times({ starts, ends, onChange }: { starts: string; ends: string; onChange: (p: { starts?: string; ends?: string }) => void }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <label className="flex flex-col gap-1 text-sm font-medium text-ink">Starts
        <input type="datetime-local" className={INPUT_CLS} value={starts} onChange={(e) => onChange({ starts: e.target.value })} />
      </label>
      <label className="flex flex-col gap-1 text-sm font-medium text-ink">Ends
        <input type="datetime-local" className={INPUT_CLS} value={ends} onChange={(e) => onChange({ ends: e.target.value })} />
      </label>
    </div>
  );
}

function FormShell({ title, problem, saving, onSave, onCancel, children }: {
  title: string; problem: string | null; saving: boolean; onSave: () => void; onCancel: () => void; children: React.ReactNode;
}) {
  return (
    <div className="space-y-3 rounded-card border border-primary/30 bg-white p-4 shadow-sm">
      <p className="text-sm font-bold text-ink">{title}</p>
      {children}
      {problem && <p className="text-sm text-danger">{problem}</p>}
      <div className="flex gap-2">
        <button type="button" className={BTN_PRIMARY} disabled={saving || !!problem} onClick={onSave}>
          {saving && <Loader2 size={14} className="animate-spin" />} Save
        </button>
        <button type="button" className={BTN_SECONDARY} onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

function SaleForm({ sale, items, onDone }: { sale: Sale | null; items: ItemOption[]; onDone: () => void }) {
  const [d, setD] = useState<SaleDraft>(() => (sale ? saleDraftFrom(sale) : newSaleDraft()));
  const [saving, setSaving] = useState(false);
  const set = (p: Partial<SaleDraft>) => setD((x) => ({ ...x, ...p }));
  async function save() {
    setSaving(true);
    try {
      const res = await offersApi.saveSale(saleBody(d), sale?.id);
      toast.success(res.clashes.length ? `Saved. ${res.clashes.length} item(s) also have a batch % off: the bigger one applies.` : "Sale saved");
      onDone();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Couldn't save the sale");
    } finally {
      setSaving(false);
    }
  }
  return (
    <FormShell title={sale ? `Change ${sale.name}` : "New sale"} problem={firstSaleProblem(d)} saving={saving} onSave={save} onCancel={onDone}>
      <div className="grid gap-3 sm:grid-cols-[1fr_8rem]">
        <label className="flex flex-col gap-1 text-sm font-medium text-ink">Name
          <input className={INPUT_CLS} value={d.name} maxLength={60} placeholder="e.g. Diwali sale" onChange={(e) => set({ name: e.target.value })} />
        </label>
        <label className="flex flex-col gap-1 text-sm font-medium text-ink">% off
          <input type="number" min={1} max={90} className={INPUT_CLS} value={d.pct} onChange={(e) => set({ pct: e.target.value })} />
        </label>
      </div>
      <Times starts={d.starts} ends={d.ends} onChange={set} />
      <ItemChecklist items={items} picked={d.items} onChange={(ids) => set({ items: ids })} />
      <label className="flex items-center gap-2 text-sm text-ink">
        <input type="checkbox" checked={d.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> On
      </label>
    </FormShell>
  );
}

function CouponForm({ coupon, items, onDone }: { coupon: Coupon | null; items: ItemOption[]; onDone: () => void }) {
  const [d, setD] = useState<CouponDraft>(() => (coupon ? couponDraftFrom(coupon) : newCouponDraft()));
  const [saving, setSaving] = useState(false);
  const [someItems, setSomeItems] = useState(Boolean(coupon?.item_ids?.length));
  const set = (p: Partial<CouponDraft>) => setD((x) => ({ ...x, ...p }));
  async function save() {
    setSaving(true);
    try {
      await offersApi.saveCoupon(couponBody(d), coupon?.id);
      toast.success("Code saved");
      onDone();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Couldn't save the code");
    } finally {
      setSaving(false);
    }
  }
  const problem = firstCouponProblem(d) ?? (someItems && !d.items.length ? "Pick at least one item, or choose every item" : null);
  return (
    <FormShell title={coupon ? `Change ${coupon.code}` : "New code"} problem={problem} saving={saving} onSave={save} onCancel={onDone}>
      <div className="grid gap-3 sm:grid-cols-3">
        <label className="flex flex-col gap-1 text-sm font-medium text-ink">Code
          <input className={cn(INPUT_CLS, "uppercase")} value={d.code} maxLength={20} placeholder="DIWALI10" onChange={(e) => set({ code: e.target.value })} />
        </label>
        <div className="flex flex-col gap-1 text-sm font-medium text-ink">Discount
          <div className="flex gap-2">
            <SegmentedControl value={d.kind} onChange={(k) => set({ kind: k })} size="sm" className="shrink-0 flex-nowrap"
              options={[{ value: "pct", label: "% off" }, { value: "flat", label: "₹ off" }]} />
            <input type="number" min={1} className={cn(INPUT_CLS, "min-w-0")} value={d.value} aria-label="How much off" onChange={(e) => set({ value: e.target.value })} />
          </div>
        </div>
        <label className="flex flex-col gap-1 text-sm font-medium text-ink">Minimum order (₹)
          <input type="number" min={0} className={INPUT_CLS} value={d.minOrder} placeholder="None" onChange={(e) => set({ minOrder: e.target.value })} />
        </label>
      </div>
      <Times starts={d.starts} ends={d.ends} onChange={set} />
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="flex flex-col gap-1 text-sm font-medium text-ink">Total uses
          <input type="number" min={1} className={INPUT_CLS} value={d.maxUses} placeholder="No limit" onChange={(e) => set({ maxUses: e.target.value })} />
        </label>
        <label className="flex items-center gap-2 self-end pb-2 text-sm text-ink">
          <input type="checkbox" checked={d.oncePerCustomer} onChange={(e) => set({ oncePerCustomer: e.target.checked })} /> Once per customer
        </label>
      </div>
      <div className="flex flex-col gap-2 text-sm text-ink">
        <label className="flex items-center gap-2">
          <input type="radio" name="coupon-items" checked={!someItems} onChange={() => { setSomeItems(false); set({ items: [] }); }} /> Every item
        </label>
        <label className="flex items-center gap-2">
          <input type="radio" name="coupon-items" checked={someItems} onChange={() => setSomeItems(true)} /> Only some items
        </label>
        {someItems && <ItemChecklist items={items} picked={d.items} onChange={(ids) => set({ items: ids })} />}
      </div>
      <label className="flex items-center gap-2 text-sm text-ink">
        <input type="checkbox" checked={d.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> On
      </label>
    </FormShell>
  );
}

function RowShell({ title, badge, lines, warn, canManage, onEdit, onDelete }: {
  title: string; badge: { label: string; cls: string }; lines: string[]; warn?: string; canManage: boolean;
  onEdit: () => void; onDelete: () => void;
}) {
  return (
    <div className="flex items-start justify-between gap-3 border-b border-border px-4 py-3 last:border-b-0">
      <div className="min-w-0 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-sm font-bold text-ink">{title}</p>
          <Badge {...badge} />
          {warn && <Badge label="Clash" cls="bg-rose-50 text-rose-700" />}
        </div>
        {lines.map((l) => <p key={l} className="text-[13px] text-ink-secondary">{l}</p>)}
        {warn && (
          <p className="flex items-start gap-1.5 text-[13px] text-rose-700">
            <AlertTriangle size={14} className="mt-0.5 shrink-0" /> {warn}
          </p>
        )}
      </div>
      {canManage && (
        <div className="flex shrink-0 gap-1">
          <button type="button" aria-label={`Change ${title}`} onClick={onEdit}
            className="rounded-lg p-2 text-ink-muted hover:bg-surface-low hover:text-ink"><Pencil size={15} /></button>
          <button type="button" aria-label={`Delete ${title}`} onClick={onDelete}
            className="rounded-lg p-2 text-ink-muted hover:bg-rose-50 hover:text-rose-700"><Trash2 size={15} /></button>
        </div>
      )}
    </div>
  );
}

function Panel({ title, hint, action, children }: { title: string; hint: string; action?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="space-y-3">
      <div className="flex items-end justify-between gap-3">
        <div>
          <h2 className="text-base font-bold text-ink">{title}</h2>
          <p className="text-[13px] text-ink-muted">{hint}</p>
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

export function OffersTab({ canManage }: { canManage: boolean }) {
  const sales = useSWR("catalog/sales", offersApi.sales);
  const coupons = useSWR("coupons", offersApi.coupons);
  const items = useSWR("catalog/items:offers", () => api.catalog.listItems());
  const itemOptions = useMemo<ItemOption[]>(() => (items.data ?? []).map((i) => ({ id: i.id, name: i.name }))
    .sort((a, b) => a.name.localeCompare(b.name)), [items.data]);
  const [editSale, setEditSale] = useState<Sale | "new" | null>(null);
  const [editCoupon, setEditCoupon] = useState<Coupon | "new" | null>(null);

  async function removeSale(s: Sale) {
    if (!window.confirm(`Delete ${s.name}? Its items go back to their normal price.`)) return;
    try { await offersApi.deleteSale(s.id); toast.success("Sale deleted"); sales.mutate(); }
    catch (e) { toast.error(e instanceof Error ? e.message : "Couldn't delete the sale"); }
  }
  async function removeCoupon(c: Coupon) {
    if (!window.confirm(`Delete ${c.code}?`)) return;
    try { await offersApi.deleteCoupon(c.id); toast.success("Code deleted"); coupons.mutate(); }
    catch (e) { toast.error(e instanceof Error ? e.message : "Couldn't delete the code"); }
  }
  const addButton = (label: string, onClick: () => void) => canManage && (
    <button type="button" className={BTN_PRIMARY} onClick={onClick}><Plus size={14} /> {label}</button>
  );
  const empty = (words: string) => <p className="px-4 py-6 text-center text-sm text-ink-muted">{words}</p>;
  const loading = <div className="flex justify-center py-6"><Loader2 size={16} className="animate-spin text-ink-muted" /></div>;

  return (
    <div className="space-y-8">
      <Panel title="Sales" hint="One % off picked items for a time. The shop and chat show the old price struck out."
        action={addButton("New sale", () => setEditSale("new"))}>
        {editSale && (
          <SaleForm key={editSale === "new" ? "new" : editSale.id} sale={editSale === "new" ? null : editSale} items={itemOptions}
            onDone={() => { setEditSale(null); sales.mutate(); }} />
        )}
        <div className="rounded-card border border-border bg-white shadow-sm">
          {sales.error ? empty("Couldn't load sales.") : !sales.data ? loading : !sales.data.length ? empty("No sales yet.")
            : sales.data.map((s) => (
              <RowShell key={s.id} title={s.name} badge={status(s)} canManage={canManage}
                lines={[`${s.pct}% off · ${s.item_ids.length} ${s.item_ids.length === 1 ? "item" : "items"} · ${when(s)}`]}
                warn={s.clashes.length ? `These items also have their own batch % off: ${s.clashes.map((c) => `${c.name} (${c.batch_pct}%)`).join(", ")}. The bigger % applies, never both.` : undefined}
                onEdit={() => setEditSale(s)} onDelete={() => removeSale(s)} />
            ))}
        </div>
      </Panel>

      <Panel title="Coupon codes" hint="Customers type the code in the shop or in chat, or open an offer link from a broadcast. It applies on top of the sale price."
        action={addButton("New code", () => setEditCoupon("new"))}>
        {editCoupon && (
          <CouponForm key={editCoupon === "new" ? "new" : editCoupon.id} coupon={editCoupon === "new" ? null : editCoupon}
            items={itemOptions} onDone={() => { setEditCoupon(null); coupons.mutate(); }} />
        )}
        <div className="rounded-card border border-border bg-white shadow-sm">
          {coupons.error ? empty("Couldn't load codes.") : !coupons.data ? loading : !coupons.data.length ? empty("No codes yet.")
            : coupons.data.map((c) => (
              <RowShell key={c.id} title={c.code} badge={status(c)} canManage={canManage}
                lines={[couponWords(c), `${when(c)}${c.sent ? ` · sent to ${c.sent} in broadcasts` : ""}`]}
                onEdit={() => setEditCoupon(c)} onDelete={() => removeCoupon(c)} />
            ))}
        </div>
      </Panel>
    </div>
  );
}
