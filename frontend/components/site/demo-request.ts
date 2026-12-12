// Demo-request form logic, kept apart from the component so it can be read and tested alone.
//
// Leads go to Anril's own tenant through the public Auto-Messages intake,
// POST /api/v1/auto-messages/in/{token} (backend/app/routes/auto_messages.py). The
// browser posts form fields directly, a CORS "simple request" with no preflight,
// exactly like the hosted form.js snippet, so the per-IP rate limit counts each
// visitor. name and phone go on the lead; the other answers are kept as `extra`
// on the send-log row and written on the lead's note.
// The free audit form (audit-request.ts) sends through the same postSiteForm.

import { CONTACT_EMAIL, INDUSTRIES, MORE_INDUSTRIES } from "./content";

export const INDUSTRY_OPTIONS: readonly string[] = [...INDUSTRIES, ...MORE_INDUSTRIES].map((i) => i.name).concat("Other");

export type DemoFields = { name: string; phone: string; company: string; industry: string };
export type DemoErrors = Partial<Record<keyof DemoFields, string>>;
export type SubmitResult = { ok: true } | { ok: false; message: string };

const API_URL = process.env.NEXT_PUBLIC_API_URL || "https://aira-ai-5tfr.onrender.com";
const FORM_TOKEN = process.env.NEXT_PUBLIC_ANRIL_FORM_TOKEN || "";
const TIMEOUT_MS = 20_000;
const LINK_RE = /(https?:\/\/|www\.)/i;

/** Mirrors the backend's phone normaliser (routes/upload.py _normalize_phone), stricter on bare numbers. */
export function phoneIsValid(raw: string): boolean {
  const trimmed = raw.trim();
  const digits = trimmed.replace(/\D/g, "").replace(/^0+/, "");
  if (trimmed.startsWith("+")) return digits.length >= 8 && digits.length <= 15;
  if (digits.length === 10) return /^[6-9]/.test(digits);
  if (digits.length === 12) return /^91[6-9]/.test(digits);
  return false;
}

/** The checks every site form shares; an empty string means the value is fine. */
export function nameError(raw: string): string {
  const name = raw.trim();
  if (!name) return "Enter your name.";
  return name.length > 80 || LINK_RE.test(name) ? "Enter just your name, up to 80 characters." : "";
}

export function phoneError(raw: string): string {
  if (!raw.trim()) return "Enter your phone number.";
  return phoneIsValid(raw) ? "" : "Enter a 10-digit mobile number, or add your country code with +.";
}

export function companyError(raw: string): string {
  const company = raw.trim();
  if (!company) return "Enter your business name.";
  return company.length > 120 ? "Keep the business name under 120 characters." : "";
}

/** Drops the fields that are fine, so an empty object means the form can be sent. */
export function onlyErrors<K extends string>(checks: Record<K, string>): Partial<Record<K, string>> {
  return Object.fromEntries(Object.entries(checks).filter(([, message]) => message)) as Partial<Record<K, string>>;
}

export function validateDemo(f: DemoFields): DemoErrors {
  return onlyErrors({
    name: nameError(f.name),
    phone: phoneError(f.phone),
    company: companyError(f.company),
    industry: INDUSTRY_OPTIONS.includes(f.industry) ? "" : "Choose an industry.",
  });
}

const FAILED = `We could not send your details. Please try again, or email ${CONTACT_EMAIL}.`;

export function submitDemo(f: DemoFields, honeypot: string): Promise<SubmitResult> {
  return postSiteForm(
    { name: f.name.trim(), phone: f.phone.trim(), company: f.company.trim(), industry: f.industry },
    honeypot,
  );
}

/** Sends one public-site form to Anril's own account as a new lead. */
export async function postSiteForm(answers: Record<string, string>, honeypot: string): Promise<SubmitResult> {
  if (!FORM_TOKEN) {
    return { ok: false, message: `This form is not connected yet. Please email ${CONTACT_EMAIL}.` };
  }
  const body = new URLSearchParams({
    ...answers,
    event: "interested",
    page_url: window.location.href,
    _src: "form",
    _hp: honeypot,
  });
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), TIMEOUT_MS);
  try {
    const res = await fetch(`${API_URL}/api/v1/auto-messages/in/${encodeURIComponent(FORM_TOKEN)}`, {
      method: "POST",
      body,
      signal: controller.signal,
    });
    if (res.ok) return { ok: true };
    if (res.status === 429) return { ok: false, message: "Too many tries. Please wait a few minutes and try again." };
    if (res.status === 422) return { ok: false, message: "Please check your phone number and try again." };
    return { ok: false, message: FAILED };
  } catch {
    return { ok: false, message: FAILED };
  } finally {
    window.clearTimeout(timer);
  }
}
