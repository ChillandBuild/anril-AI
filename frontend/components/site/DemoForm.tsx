"use client";

import Link from "next/link";
import ui from "./site.module.css";
import { INDUSTRY_OPTIONS, submitDemo, validateDemo, type DemoFields } from "./demo-request";
import { FormDone, FormField, Honeypot } from "./FormParts";
import { useSiteForm } from "./useSiteForm";
import s from "./Demo.module.css";

const EMPTY: DemoFields = { name: "", phone: "", company: "", industry: "" };
const ORDER = ["name", "phone", "company", "industry"] as const;

/** The demo request, at the foot of every public page. */
export function DemoForm() {
  const { fields, field, input, status, sending, formRef, doneRef, onSubmit } = useSiteForm({
    form: "demo", empty: EMPTY, order: ORDER, validate: validateDemo, submit: submitDemo,
  });

  if (status.kind === "sent") {
    return (
      <FormDone titleRef={doneRef} title="Thank you. We have your details.">
        We will contact you on {fields.phone.trim()} to set up your demo.
      </FormDone>
    );
  }

  return (
    <form ref={formRef} className={s.form} noValidate onSubmit={onSubmit} aria-busy={sending}>
      <FormField {...field("name")} label="Your name">
        {(a) => <input {...a} {...input("name")} autoComplete="name" maxLength={80} />}
      </FormField>
      <FormField {...field("phone")} label="Phone number">
        {(a) => <input {...a} {...input("phone")} type="tel" inputMode="tel" autoComplete="tel" maxLength={20} />}
      </FormField>
      <FormField {...field("company")} label="Business name">
        {(a) => <input {...a} {...input("company")} autoComplete="organization" maxLength={120} />}
      </FormField>
      <FormField {...field("industry")} label="Industry" lifted>
        {(a) => (
          <select {...a} {...input("industry")}>
            <option value="">Choose one</option>
            {INDUSTRY_OPTIONS.map((o) => <option key={o} value={o}>{o}</option>)}
          </select>
        )}
      </FormField>
      <Honeypot form="demo" />
      <p className={s.consent}>
        By requesting a demo you agree that Anril AI may contact you about it. See our{" "}
        <Link prefetch={false} href="/privacy-policy">Privacy Policy</Link>.
      </p>
      <button className={`${ui.btn} ${s.submit}`} type="submit" disabled={sending}>
        {sending ? "Sending…" : "Book a demo"}
      </button>
      <p className={s.note} role="alert">{status.kind === "error" ? status.message : ""}</p>
    </form>
  );
}
