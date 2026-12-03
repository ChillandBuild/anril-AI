"use client";

import { useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import { lookupPincode, type NewAddress } from "@/lib/shopApi";

// A new delivery address. The pincode fills city and state; the phone may be left blank (the server then
// uses the customer's WhatsApp number). The server checks everything again (shop_orders._clean_address).

export type AddressErrors = Partial<Record<keyof NewAddress, string>>;

export const PINCODE = /^[1-9][0-9]{5}$/;

export const emptyAddress = (name = ""): NewAddress => ({ name, phone: "", line1: "", line2: "", city: "", state: "", pincode: "" });

/** Same rules and words as the server, so the customer is told before the button does anything. */
export function validateAddress(a: NewAddress): AddressErrors {
  const out: AddressErrors = {};
  if (!a.name.trim()) out.name = "Add the name to deliver to.";
  let digits = a.phone.replace(/\D/g, "");
  if (digits.length === 12 && digits.startsWith("91")) digits = digits.slice(2);
  else if (digits.length === 11 && digits.startsWith("0")) digits = digits.slice(1);
  if (a.phone.trim() && digits.length !== 10) out.phone = "Add a 10-digit phone number for the delivery.";
  if (!a.line1.trim()) out.line1 = "Add your house and street.";
  if (!PINCODE.test(a.pincode.replace(/\s/g, ""))) out.pincode = "Add a 6-digit pincode.";
  return out;
}

export type PlaceFill = { city: string; state: string };

/**
 * A pincode lookup came back. City and state that are empty, or still exactly what the last lookup put
 * there, take the new answer (blank when the lookup found nothing); anything the customer typed stays.
 * Returns the address and what the lookup filled this time.
 */
export function applyPincodeFill(
  cur: NewAddress,
  filled: PlaceFill,
  found: { city: string | null; state: string | null },
): { next: NewAddress; filled: PlaceFill } {
  const pick = (k: keyof PlaceFill) => {
    const auto = !cur[k] || cur[k] === filled[k];
    return auto ? { value: found[k] || "", filled: found[k] || "" } : { value: cur[k], filled: filled[k] };
  };
  const city = pick("city");
  const state = pick("state");
  return { next: { ...cur, city: city.value, state: state.value }, filled: { city: city.filled, state: state.filled } };
}

export function AddressForm({ token, value, onChange, errors }: {
  token: string;
  value: NewAddress;
  onChange: (next: NewAddress) => void;
  errors: AddressErrors;
}) {
  const [finding, setFinding] = useState(false);
  const latest = useRef(value);
  latest.current = value;
  const filledFor = useRef<string | null>(null);
  // What the last lookup put in city and state, so a new pincode replaces those but never typed text.
  const filled = useRef<PlaceFill>({ city: "", state: "" });
  const pin = value.pincode.replace(/\s/g, "");

  // Fill city and state from a full pincode, once per pincode: a new pincode replaces what the last lookup
  // filled (or blanks it when nothing is found), never what the customer typed.
  useEffect(() => {
    if (!PINCODE.test(pin) || filledFor.current === pin) return;
    filledFor.current = pin;
    let live = true;
    setFinding(true);
    const fill = (found: { city: string | null; state: string | null }) => {
      if (!live) return;
      const out = applyPincodeFill(latest.current, filled.current, found);
      filled.current = out.filled;
      onChange(out.next);
    };
    lookupPincode(token, pin)
      .then(fill)
      .catch(() => fill({ city: null, state: null }))
      .finally(() => { if (live) setFinding(false); });
    return () => { live = false; setFinding(false); };
  }, [pin, token, onChange]);

  const set = (k: keyof NewAddress) => (e: React.ChangeEvent<HTMLInputElement>) => onChange({ ...latest.current, [k]: e.target.value });

  return (
    <div className="grid grid-cols-2 gap-x-3 gap-y-3">
      <Field className="col-span-2" label="Full name" error={errors.name}>
        <input value={value.name} onChange={set("name")} autoComplete="name" className={input(errors.name)} />
      </Field>
      <Field className="col-span-2" label="Phone for delivery" hint="Leave blank to use your WhatsApp number" error={errors.phone}>
        <input value={value.phone} onChange={set("phone")} type="tel" inputMode="tel" autoComplete="tel" className={input(errors.phone)} />
      </Field>
      <Field className="col-span-2" label="House no., building, street" error={errors.line1}>
        <input value={value.line1} onChange={set("line1")} autoComplete="address-line1" className={input(errors.line1)} />
      </Field>
      <Field className="col-span-2" label="Area, landmark (optional)">
        <input value={value.line2} onChange={set("line2")} autoComplete="address-line2" className={input()} />
      </Field>
      <Field className="col-span-2" label="Pincode" error={errors.pincode}>
        <div className="relative">
          <input
            value={value.pincode}
            onChange={(e) => onChange({ ...latest.current, pincode: e.target.value.replace(/[^\d]/g, "").slice(0, 6) })}
            inputMode="numeric"
            autoComplete="postal-code"
            className={`${input(errors.pincode)} pr-10 tracking-[.12em]`}
          />
          {finding && <Loader2 size={16} className="absolute right-3 top-1/2 -translate-y-1/2 animate-spin text-[#5F6A66]" aria-label="Finding your city" />}
        </div>
      </Field>
      <Field label="City">
        <input value={value.city} onChange={set("city")} autoComplete="address-level2" className={input()} />
      </Field>
      <Field label="State">
        <input value={value.state} onChange={set("state")} autoComplete="address-level1" className={input()} />
      </Field>
    </div>
  );
}

// 16px text so iPhones don't zoom into the field.
function input(error?: string) {
  return `h-12 w-full rounded-xl border bg-white px-3.5 text-[16px] text-[#13201C] outline-none transition placeholder:text-[#A7B3AF] focus:border-[#0E5E52] focus:ring-2 focus:ring-[#0E5E52]/15 ${error ? "border-[#C2412D]" : "border-[#D7E0DD]"}`;
}

function Field({ label, hint, error, className = "", children }: {
  label: string; hint?: string; error?: string; className?: string; children: React.ReactNode;
}) {
  return (
    <label className={`block min-w-0 ${className}`}>
      <span className="mb-1.5 block text-[13px] font-semibold text-[#2E3633]">{label}</span>
      {children}
      {error ? (
        <span className="mt-1 block text-[12.5px] font-semibold text-[#C2412D]">{error}</span>
      ) : hint ? (
        <span className="mt-1 block text-[12.5px] text-[#5F6A66]">{hint}</span>
      ) : null}
    </label>
  );
}
