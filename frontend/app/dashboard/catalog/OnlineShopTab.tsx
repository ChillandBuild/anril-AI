"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { Check, X, Download, GripVertical, ImagePlus, Info, Loader2, QrCode, Trash2 } from "lucide-react";
import { DndContext, PointerSensor, TouchSensor, closestCenter, useSensor, useSensors, type DragEndEvent } from "@dnd-kit/core";
import { SortableContext, arrayMove, useSortable, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { QRCodeCanvas } from "qrcode.react";
import { SwitchPill } from "@/components/ui/controls";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import { cn } from "@/lib/utils";
import { pngFileName } from "@/lib/qrLinks";
import {
  ACCEPT_WAITS, RETURN_POLICY_MAX, emptyForm, formFromSettings, settingsFromForm, shopSettingsApi, validate,
  type CounterQr, type ShopForm, type WelcomeOn,
} from "@/lib/shopSettingsApi";

const inputCls = "h-10 w-full rounded-xl border border-border bg-white px-3 text-sm outline-none transition-colors focus:border-primary disabled:bg-surface-low disabled:text-ink-muted";

function Card({ title, hint, children }: { title: string; hint?: string; children: React.ReactNode }) {
  return (
    <section className="rounded-card border border-border bg-white p-4 shadow-sm md:p-5">
      <h3 className="font-display text-base font-bold text-ink">{title}</h3>
      {hint && <p className="mt-0.5 text-sm text-ink-muted">{hint}</p>}
      <div className="mt-4 space-y-4">{children}</div>
    </section>
  );
}

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-sm font-semibold text-ink">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-xs text-ink-muted">{hint}</span>}
    </label>
  );
}

function Rupees({ value, onChange, disabled, placeholder }: { value: string; onChange: (v: string) => void; disabled: boolean; placeholder?: string }) {
  return (
    <div className="relative">
      <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-sm text-ink-muted">₹</span>
      <input value={value} onChange={(e) => onChange(e.target.value)} disabled={disabled} inputMode="decimal" placeholder={placeholder} className={cn(inputCls, "pl-7")} />
    </div>
  );
}

function SwitchRow({ title, hint, on, onChange, disabled }: { title: string; hint: string; on: boolean; onChange: (v: boolean) => void; disabled: boolean }) {
  return (
    <div className="flex items-start justify-between gap-4">
      <div className="min-w-0">
        <p className="text-sm font-semibold text-ink">{title}</p>
        <p className="mt-0.5 text-sm text-ink-muted">{hint}</p>
      </div>
      <SwitchPill on={on} onChange={onChange} disabled={disabled} aria-label={title} />
    </div>
  );
}

const WELCOME_CHOICES: { value: WelcomeOn; title: string; hint: string }[] = [
  { value: "first_message", title: "Only their first message", hint: "New customers get the menu. After that, “Hi” goes to the AI." },
  { value: "every_hi", title: "Every time", hint: "Any customer who just says hi, hello or good morning gets the menu." },
];

function WelcomeChoice({ value, onChange, disabled }: { value: WelcomeOn; onChange: (v: WelcomeOn) => void; disabled: boolean }) {
  return (
    <div role="radiogroup" aria-label="When to send the welcome menu" className="grid gap-2 sm:grid-cols-2">
      {WELCOME_CHOICES.map((c) => {
        const on = value === c.value;
        return (
          <button key={c.value} type="button" role="radio" aria-checked={on} disabled={disabled} onClick={() => onChange(c.value)}
            className={cn("flex items-start gap-2.5 rounded-xl border p-3 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-60",
              on ? "border-primary bg-primary/5" : "border-border bg-white hover:bg-surface-low")}>
            <span className={cn("mt-0.5 grid h-4 w-4 shrink-0 place-items-center rounded-full border", on ? "border-primary" : "border-border")}>
              {on && <span className="h-2 w-2 rounded-full bg-primary" />}
            </span>
            <span className="min-w-0">
              <span className="block text-sm font-semibold text-ink">{c.title}</span>
              <span className="mt-0.5 block text-xs text-ink-muted">{c.hint}</span>
            </span>
          </button>
        );
      })}
    </div>
  );
}

function CategoryRow({ name, disabled, onRemove }: { name: string; disabled: boolean; onRemove: () => void }) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id: name, disabled });
  return (
    <li
      ref={setNodeRef}
      style={{ transform: CSS.Transform.toString(transform), transition, opacity: isDragging ? 0.6 : 1 }}
      className="flex h-8 items-center gap-1.5 rounded-xl border border-primary bg-primary/5 pl-1.5 pr-2 text-sm font-semibold text-ink"
    >
      {!disabled && (
        <button type="button" {...attributes} {...listeners} aria-label={`Drag ${name} to change the order`}
          className="grid h-7 w-6 shrink-0 cursor-grab touch-none place-items-center text-ink-muted active:cursor-grabbing">
          <GripVertical size={15} />
        </button>
      )}
      <span className={cn("min-w-0 flex-1 truncate", disabled && "pl-1.5")}>{name}</span>
      {!disabled && (
        <button type="button" onClick={onRemove} aria-label={`Hide ${name}`} className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-ink-muted hover:bg-white">
          <X size={15} />
        </button>
      )}
    </li>
  );
}

function CounterQrBlock({ qr }: { qr: CounterQr }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  function download() {
    const href = canvasRef.current?.toDataURL("image/png");
    if (!href) return;
    const a = document.createElement("a");
    a.href = href;
    a.download = pngFileName(qr.name, qr.code);
    a.click();
  }
  return (
    <div className="flex flex-col items-start gap-3 sm:flex-row sm:items-center">
      <QRCodeCanvas ref={canvasRef} value={qr.url} size={512} level="M" marginSize={2} role="img" aria-label="QR code that opens your shop's WhatsApp chat"
        className="rounded-xl border border-border" style={{ width: 128, height: 128 }} />
      <div>
        <p className="text-sm text-ink-muted">Print this and keep it at the counter. Customers scan it and your WhatsApp chat opens.</p>
        <button type="button" onClick={download} className="mt-2 inline-flex h-10 items-center gap-1.5 rounded-xl border border-border px-3 text-sm font-semibold text-ink hover:bg-surface-low">
          <Download size={14} /> Download QR picture
        </button>
      </div>
    </div>
  );
}

const COD_MESSAGE_TEXT: Record<string, string> = {
  PENDING: "WhatsApp is checking your Confirm message. It usually takes a few minutes.",
  REJECTED: "WhatsApp refused your Confirm message.",
  MISSING: "WhatsApp hasn't got your Confirm message yet.",
};

/** Cash on delivery's Confirm message isn't approved yet: it is sent for approval from Set up templates only. */
export function CodConfirmNote({ status, canTemplates }: { status: string; canTemplates: boolean }) {
  return (
    <p className="flex items-start gap-2 rounded-xl bg-surface-low px-3 py-2 text-sm text-ink-muted">
      <Info size={15} className="mt-0.5 shrink-0" />
      <span>
        {COD_MESSAGE_TEXT[status] ?? "WhatsApp paused or turned off your Confirm message."}
        {status !== "PENDING" && canTemplates && (
          <>
            {" "}
            <Link href="/dashboard/templates/setup?focus=cod_confirm" className="font-semibold text-primary underline">
              Set up in Templates →
            </Link>
          </>
        )}
        {" "}Until then, customers who haven&apos;t messaged you in the last 24 hours get a call from you to confirm. We&apos;ll tell you who to call.
      </span>
    </p>
  );
}

export function OnlineShopTab({ canManage }: { canManage: boolean }) {
  const { role, permissions } = useAuthRole();
  const canTemplates = role === "owner" || permissions.includes("templates.manage");
  const [form, setForm] = useState<ShopForm>(emptyForm);
  const [savedKey, setSavedKey] = useState("");
  const [available, setAvailable] = useState<string[]>([]);
  const [linkExample, setLinkExample] = useState("");
  const [razorpayConnected, setRazorpayConnected] = useState(true);
  const [codMessage, setCodMessage] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [justSaved, setJustSaved] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [qr, setQr] = useState<CounterQr | null>(null);
  const [qrBusy, setQrBusy] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }), useSensor(TouchSensor, { activationConstraint: { delay: 150, tolerance: 6 } }));
  const ro = !canManage;

  const load = useCallback(() => {
    shopSettingsApi.get()
      .then((view) => {
        const f = formFromSettings(view.settings);
        setForm(f);
        setSavedKey(JSON.stringify(f));
        setAvailable(view.categories_available);
        setLinkExample(view.shop_link_example);
        setRazorpayConnected(view.razorpay_connected !== false);
        setCodMessage(view.cod_confirm_message ?? null);
        setLoadError(null);
      })
      .catch((e) => setLoadError(e instanceof Error ? e.message : "Couldn't load your online shop settings"))
      .finally(() => setLoading(false));
  }, []);
  useEffect(load, [load]);

  const dirty = !loading && JSON.stringify(form) !== savedKey;
  // Ticked ones keep their order; the rest follow. A saved category with no products left still shows, so it can be removed.
  const unticked = useMemo(() => available.filter((c) => !form.categories.includes(c)), [available, form.categories]);

  function set<K extends keyof ShopForm>(key: K, value: ShopForm[K]) {
    setForm((f) => ({ ...f, [key]: value }));
    setJustSaved(false);
  }

  function onDragEnd(e: DragEndEvent) {
    if (!e.over || e.active.id === e.over.id) return;
    const from = form.categories.indexOf(String(e.active.id));
    const to = form.categories.indexOf(String(e.over.id));
    if (from >= 0 && to >= 0) set("categories", arrayMove(form.categories, from, to));
  }

  async function onBanner(file: File | undefined) {
    if (!file) return;
    setUploading(true);
    setError(null);
    try {
      const { url } = await shopSettingsApi.uploadBanner(file);
      set("bannerUrl", url);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't upload that picture");
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  }

  async function save() {
    const problem = validate(form);
    if (problem) return setError(problem);
    setSaving(true);
    setError(null);
    try {
      const saved = formFromSettings(await shopSettingsApi.save(settingsFromForm(form)));
      setForm(saved);
      setSavedKey(JSON.stringify(saved));
      setJustSaved(true);
      // Turning on COD sends the Confirm message to WhatsApp for approval: show where that stands.
      shopSettingsApi.get().then((view) => setCodMessage(view.cod_confirm_message ?? null)).catch(() => {});
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't save. Try again.");
    } finally {
      setSaving(false);
    }
  }

  async function makeQr() {
    setQrBusy(true);
    setError(null);
    try {
      setQr(await shopSettingsApi.counterQr());
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't make the QR. Try again.");
    } finally {
      setQrBusy(false);
    }
  }

  if (loading) return <div className="min-h-[240px] animate-pulse rounded-card bg-surface-low" />;
  if (loadError) {
    return (
      <div className="rounded-card border border-danger/30 bg-danger/5 px-4 py-3 text-sm text-danger">
        {loadError}{" "}
        <button type="button" onClick={() => { setLoading(true); load(); }} className="font-semibold underline">Try again</button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {ro && <p className="rounded-xl bg-surface-low px-3 py-2 text-sm text-ink-muted">You can see these settings but not change them.</p>}

      <Card title="Online shop" hint="Customers shop from a private link we send on WhatsApp. Each customer gets their own link.">
        <SwitchRow title="Online shop on" on={form.enabled} onChange={(v) => set("enabled", v)} disabled={ro}
          hint={form.enabled ? "Customers can browse and order through the link." : "Off: the link will not open the shop."} />
        {linkExample && <p className="break-all rounded-xl bg-surface-low px-3 py-2 font-mono text-xs text-ink-muted">{linkExample}</p>}
        {!razorpayConnected && (
          <p className="flex items-start gap-2 rounded-xl bg-surface-low px-3 py-2 text-sm text-ink-muted">
            <Info size={15} className="mt-0.5 shrink-0" />
            <span>
              Connect Razorpay in{" "}
              <Link href="/dashboard/settings/connect-channels" className="font-semibold text-ink underline-offset-2 hover:underline">Settings › Connect channels</Link>
              {" "}to take online payments.{form.codEnabled ? " Until then customers can pay cash on delivery." : " Until then customers can't pay, so turn on cash on delivery below."}
            </span>
          </p>
        )}
      </Card>

      <Card title="WhatsApp welcome menu" hint="A message with three buttons: View catalogue, My orders and Talk to us. Customers who type “catalogue” or “products” always get it.">
        <div>
          <span className="mb-2 block text-sm font-semibold text-ink">When a customer says hi</span>
          <WelcomeChoice value={form.welcomeOn} onChange={(v) => set("welcomeOn", v)} disabled={ro} />
        </div>
      </Card>

      <Card title="Banner" hint="A wide picture at the top of your shop. JPG or PNG, up to 2 MB.">
        {form.bannerUrl ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={form.bannerUrl} alt="Shop banner" className="aspect-[3/1] w-full rounded-xl border border-border object-cover" />
        ) : (
          <div className="grid aspect-[3/1] w-full place-items-center rounded-xl border border-dashed border-border bg-surface-low text-sm text-ink-muted">No banner yet</div>
        )}
        {!ro && (
          <div className="flex flex-wrap gap-2">
            <input ref={fileRef} type="file" accept="image/jpeg,image/png" className="hidden" onChange={(e) => onBanner(e.target.files?.[0])} />
            <button type="button" disabled={uploading} onClick={() => fileRef.current?.click()}
              className="inline-flex h-10 items-center gap-1.5 rounded-xl border border-border px-3 text-sm font-semibold text-ink hover:bg-surface-low disabled:opacity-50">
              {uploading ? <Loader2 size={14} className="animate-spin" /> : <ImagePlus size={14} />} {form.bannerUrl ? "Change picture" : "Upload picture"}
            </button>
            {form.bannerUrl && (
              <button type="button" onClick={() => set("bannerUrl", null)}
                className="inline-flex h-10 items-center gap-1.5 rounded-xl border border-border px-3 text-sm font-semibold text-ink-muted hover:bg-surface-low">
                <Trash2 size={14} /> Remove
              </button>
            )}
          </div>
        )}
      </Card>

      <Card title="Categories" hint="Tick the categories to show as tabs in your shop. Drag to change the order. Set a product's category on its item page.">
        {form.categories.length === 0 && unticked.length === 0 ? (
          <p className="text-sm text-ink-muted">No categories yet. Add a Category to your Ready products and they will show up here.</p>
        ) : (
          <>
            {form.categories.length > 0 && (
              <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={onDragEnd}>
                <SortableContext items={form.categories} strategy={verticalListSortingStrategy}>
                  <ul className="grid gap-2 sm:grid-cols-2">
                    {form.categories.map((c) => (
                      <CategoryRow key={c} name={c} disabled={ro} onRemove={() => set("categories", form.categories.filter((x) => x !== c))} />
                    ))}
                  </ul>
                </SortableContext>
              </DndContext>
            )}
            {unticked.length > 0 && (
              <div>
                <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-ink-muted">Not shown</p>
                <div className="flex flex-wrap gap-2">
                  {unticked.map((c) => (
                    <button key={c} type="button" disabled={ro} onClick={() => set("categories", [...form.categories, c])}
                      className="inline-flex h-8 items-center rounded-xl border border-border bg-white px-3 text-xs font-bold text-ink hover:bg-surface-low disabled:opacity-60">
                      {c}
                    </button>
                  ))}
                </div>
              </div>
            )}
            {form.categories.length === 0 && <p className="text-sm text-ink-muted">Nothing ticked: customers see all products in one list.</p>}
          </>
        )}
      </Card>

      <Card title="Return policy" hint="Customers see this on the cart page.">
        <Field label="What is your return policy?">
          <textarea value={form.returnPolicy} maxLength={RETURN_POLICY_MAX} disabled={ro} rows={3} onChange={(e) => set("returnPolicy", e.target.value)}
            className="w-full rounded-xl border border-border bg-white px-3 py-2 text-sm outline-none focus:border-primary disabled:bg-surface-low" placeholder="Return within 7 days if unused and in the original packing." />
          <span className="mt-1 block text-right text-xs text-ink-muted">{form.returnPolicy.length}/{RETURN_POLICY_MAX}</span>
        </Field>
      </Card>

      <Card title="Delivery">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Delivery charge"><Rupees value={form.deliveryCharge} onChange={(v) => set("deliveryCharge", v)} disabled={ro} placeholder="60" /></Field>
          <Field label="Free delivery above" hint="Leave blank to always charge delivery.">
            <Rupees value={form.freeAbove} onChange={(v) => set("freeAbove", v)} disabled={ro} placeholder="1500" />
          </Field>
        </div>
        <div>
          <span className="mb-1 block text-sm font-semibold text-ink">Arrives in</span>
          <div className="flex items-center gap-2">
            <input value={form.minDays} onChange={(e) => set("minDays", e.target.value)} disabled={ro} inputMode="numeric" aria-label="Earliest days" className={cn(inputCls, "w-20 text-center")} />
            <span className="text-sm text-ink-muted">to</span>
            <input value={form.maxDays} onChange={(e) => set("maxDays", e.target.value)} disabled={ro} inputMode="numeric" aria-label="Latest days" className={cn(inputCls, "w-20 text-center")} />
            <span className="text-sm text-ink-muted">days</span>
          </div>
        </div>
      </Card>

      <Card title="Cash on delivery" hint="Customers pay the courier when the parcel arrives. They confirm each order on WhatsApp first.">
        <SwitchRow title="Allow cash on delivery" on={form.codEnabled} onChange={(v) => set("codEnabled", v)} disabled={ro}
          hint={form.codEnabled ? "Customers can choose cash on delivery at checkout." : "Off: customers must pay online."} />
        {form.codEnabled && (
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Extra charge" hint="Added to the bill for cash on delivery.">
              <Rupees value={form.codCharge} onChange={(v) => set("codCharge", v)} disabled={ro} placeholder="30" />
            </Field>
            <Field label="Maximum order" hint="Bigger orders must pay online. Leave blank for no limit.">
              <Rupees value={form.codMax} onChange={(v) => set("codMax", v)} disabled={ro} placeholder="5000" />
            </Field>
          </div>
        )}
        {form.codEnabled && codMessage && codMessage !== "APPROVED" && (
          <CodConfirmNote status={codMessage} canTemplates={canTemplates} />
        )}
      </Card>

      <Card title="Pickup" hint="For customers who order inside WhatsApp. The Anril team turns WhatsApp ordering on for your shop.">
        <SwitchRow title="Allow pickup" on={form.pickupEnabled} onChange={(v) => set("pickupEnabled", v)} disabled={ro}
          hint={form.pickupEnabled ? "Customers choose Delivery or Pick up. Pickup has no delivery charge." : "Off: every order is delivered."} />
        {form.pickupEnabled && (
          <Field label="Pickup address" hint="Sent to the customer when the order is ready.">
            <input value={form.pickupAddress} onChange={(e) => set("pickupAddress", e.target.value)} disabled={ro} maxLength={200}
              placeholder="Shop name, street, area, city" className={inputCls} />
          </Field>
        )}
        {form.pickupEnabled && !form.codEnabled && (
          <p className="text-sm text-ink-muted">Pay at the shop follows Cash on delivery: turn that on to let pickup customers pay at the counter.</p>
        )}
      </Card>

      <Card title="Accept orders first" hint="For customers who order inside WhatsApp. Useful when you must check stock or a prescription first.">
        <SwitchRow title="Accept each order before the customer pays" on={form.acceptFirst} onChange={(v) => set("acceptFirst", v)} disabled={ro}
          hint={form.acceptFirst ? "You get Accept / Decline for each new order. The customer pays after you accept." : "Off: customers pay right after ordering."} />
        {form.acceptFirst && (
          <Field label="Wait for your answer" hint="No answer in this time: the order is cancelled and the customer is told.">
            <select value={form.acceptWaitMinutes} onChange={(e) => set("acceptWaitMinutes", Number(e.target.value))} disabled={ro} className={inputCls}>
              {ACCEPT_WAITS.map((w) => <option key={w.minutes} value={w.minutes}>{w.label}</option>)}
            </select>
          </Field>
        )}
      </Card>

      {canManage && (
        <Card title="Share" hint="A counter QR that opens your shop's WhatsApp chat with “Hi”. It works without pressing Save.">
          {qr ? (
            <CounterQrBlock qr={qr} />
          ) : (
            <button type="button" onClick={makeQr} disabled={qrBusy}
              className="inline-flex h-10 items-center gap-1.5 rounded-xl border border-border px-3 text-sm font-semibold text-ink hover:bg-surface-low disabled:opacity-50">
              {qrBusy ? <Loader2 size={14} className="animate-spin" /> : <QrCode size={14} />} Make counter QR
            </button>
          )}
        </Card>
      )}

      {error && <div role="alert" className="rounded-card border border-danger/30 bg-danger/5 px-4 py-3 text-sm text-danger">{error}</div>}

      {canManage && (
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" onClick={save} disabled={!dirty || saving}
            className="inline-flex h-10 items-center gap-1.5 rounded-xl bg-primary px-5 text-sm font-bold text-white hover:bg-primary-dark disabled:opacity-40">
            {saving && <Loader2 size={14} className="animate-spin" />} Save
          </button>
          {dirty && <span className="text-xs font-semibold text-amber-700">Unsaved changes</span>}
          {justSaved && !dirty && <span className="inline-flex items-center gap-1 text-xs font-semibold text-success"><Check size={13} /> Saved</span>}
        </div>
      )}
    </div>
  );
}
