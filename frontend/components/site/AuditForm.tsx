"use client";

import Link from "next/link";
import ui from "./site.module.css";
import { submitAudit, validateAudit, type AuditFields } from "./audit-request";
import { INDUSTRY_OPTIONS } from "./demo-request";
import { FormDone, FormField, Honeypot } from "./FormParts";
import { useSiteForm } from "./useSiteForm";
import s from "./Demo.module.css";

const EMPTY: AuditFields = { name: "", phone: "", company: "", website: "", businessType: "", city: "" };
const ORDER = ["name", "phone", "company", "website", "businessType", "city"] as const;

/** The free AI website audit request. */
export function AuditForm() {
  const { field, input, status, sending, formRef, doneRef, onSubmit } = useSiteForm({
    form: "audit", empty: EMPTY, order: ORDER, validate: validateAudit, submit: submitAudit,
  });

  if (status.kind === "sent") {
    return (
      <FormDone titleRef={doneRef} title="Thank you. We have your details.">
        We will send your free AI website audit on WhatsApp.
      </FormDone>
    );
  }

  return (
    <form ref={formRef} className={s.form} noValidate onSubmit={onSubmit} aria-busy={sending}>
      <FormField {...field("name")} label="Your name">
        {(a) => <input {...a} {...input("name")} autoComplete="name" maxLength={80} />}
      </FormField>
      <FormField {...field("phone")} label="WhatsApp number">
        {(a) => <input {...a} {...input("phone")} type="tel" inputMode="tel" autoComplete="tel" maxLength={20} />}
      </FormField>
      <FormField {...field("company")} label="Business name">
        {(a) => <input {...a} {...input("company")} autoComplete="organization" maxLength={120} />}
      </FormField>
      <FormField {...field("website")} label="Website (leave empty if none)">
        {(a) => <input {...a} {...input("website")} inputMode="url" autoComplete="url" autoCapitalize="none" spellCheck={false} maxLength={200} />}
      </FormField>
      <FormField {...field("businessType")} label="Type of business" lifted>
        {(a) => (
          <select {...a} {...input("businessType")}>
            <option value="">Choose one</option>
            {INDUSTRY_OPTIONS.map((o) => <option key={o} value={o}>{o}</option>)}
          </select>
        )}
      </FormField>
      <FormField {...field("city")} label="City">
        {(a) => <input {...a} {...input("city")} autoComplete="address-level2" maxLength={60} />}
      </FormField>
      <Honeypot form="audit" />
      <p className={s.consent}>
        By asking for an audit you agree that Anril AI may contact you about it on WhatsApp and by phone. See our{" "}
        <Link prefetch={false} href="/privacy-policy">Privacy Policy</Link>.
      </p>
      <button className={`${ui.btn} ${s.submit}`} type="submit" disabled={sending}>
        {sending ? "Sending…" : "Get my free audit"}
      </button>
      <p className={s.note} role="alert">{status.kind === "error" ? status.message : ""}</p>
    </form>
  );
}
