import type { BillNumberSeries, BusinessDetails } from "@/lib/businessDetailsApi";
import { IFSC_PATTERN, PAN_PATTERN, UPI_PATTERN } from "./taxSplit";

export type FieldErrors = Partial<
  Record<"gstin" | "pan" | "bank_ifsc" | "upi_id" | "bank_account_number" | "state_code" | "credit_note_prefix", string>
>;

export const GSTIN_PATTERN = /^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/;

/** The bill and credit-note prefixes as the server stores them (trimmed, capitals; a credit note falls back to CN). */
function prefixes(d: Pick<BusinessDetails, "bill_prefix" | "credit_note_prefix">): [string, string] {
  return [d.bill_prefix.trim().toUpperCase(), d.credit_note_prefix.trim().toUpperCase() || "CN"];
}

/** What is wrong with the typed details, in plain words, per field. An empty object means good to save.
 *  `saved` is the profile as last loaded: like the server, a bill prefix equal to the credit-note prefix is refused
 *  only when one of the two prefixes changed in this edit, so an older clash can still save its other fields. */
export function businessDetailErrors(d: BusinessDetails, saved?: BusinessDetails | null): FieldErrors {
  const errors: FieldErrors = {};
  const gstin = d.gstin.trim();
  if (gstin && !GSTIN_PATTERN.test(gstin)) errors.gstin = "Doesn't look like a valid GSTIN";
  if (d.pan.trim() && !PAN_PATTERN.test(d.pan.trim())) errors.pan = "Doesn't look like a valid PAN (like ABCDE1234F)";
  if (d.bank_ifsc.trim() && !IFSC_PATTERN.test(d.bank_ifsc.trim())) {
    errors.bank_ifsc = "Doesn't look like a valid IFSC (like SBIN0001234)";
  }
  if (d.upi_id.trim() && !UPI_PATTERN.test(d.upi_id.trim())) {
    errors.upi_id = "Doesn't look like a UPI ID (like shopname@upi)";
  }
  const acct = d.bank_account_number.trim();
  if (acct && !acct.startsWith("•") && !/^[0-9]{5,20}$/.test(acct)) {
    errors.bank_account_number = "Digits only, 5 to 20 of them";
  }
  if (d.state_code.trim() && !/^[0-9]{2}$/.test(d.state_code.trim())) errors.state_code = "Two digits";
  const [billPrefix, cnPrefix] = prefixes(d);
  const touched = !saved || prefixes(saved).join("|") !== `${billPrefix}|${cnPrefix}`;
  if (touched && billPrefix && cnPrefix === billPrefix) {
    errors.credit_note_prefix = "Use a different start from bills";
  }
  return errors;
}

/** What is wrong with a typed next number, or null. `next` is the number the server will give now. */
export function nextNumberProblem(series: BillNumberSeries, typed: string, next: number): string | null {
  const text = typed.trim();
  if (!/^[0-9]+$/.test(text)) return "Type a whole number, like 1046.";
  const n = Number(text);
  if (n < 1) return "The next number must be 1 or more.";
  if (n > 999999) return "The next number can be at most 999999.";
  if (n < next) {
    const last = next - 1;
    return `The next number must be more than ${last}. ${last} is already on a ${series === "bill" ? "bill" : "credit note"}.`;
  }
  return null;
}
