import { useMemo, useRef, useState, type FormEvent } from "react";
import type { SubmitResult } from "./demo-request";
import { trackLead } from "./google-ads";

type Status = { kind: "idle" } | { kind: "sending" } | { kind: "sent" } | { kind: "error"; message: string };

type Options<F> = {
  /** Prefixes the field ids, e.g. "demo" gives #demo-name. */
  form: string;
  empty: F;
  /** Field order on the page: a failed submit focuses the first bad one. */
  order: readonly (keyof F & string)[];
  validate: (fields: F) => Partial<Record<keyof F, string>>;
  submit: (fields: F, honeypot: string) => Promise<SubmitResult>;
};

/**
 * The behaviour of the public site's forms. Each field is checked as the visitor leaves it and re-checked as
 * they correct it; the whole form is checked on submit. Ignores repeat submits while one is in flight.
 */
export function useSiteForm<F extends Record<string, string>>({ form, empty, order, validate, submit }: Options<F>) {
  const [fields, setFields] = useState<F>(empty);
  const [touched, setTouched] = useState<Partial<Record<keyof F, boolean>>>({});
  const [submitted, setSubmitted] = useState(false);
  const [status, setStatus] = useState<Status>({ kind: "idle" });
  const inFlight = useRef(false);
  const formRef = useRef<HTMLFormElement>(null);
  const doneRef = useRef<HTMLHeadingElement>(null);

  const found = useMemo(() => validate(fields), [fields, validate]);

  /** Everything FormField needs for one field, except its label. */
  const field = (id: keyof F & string) => ({
    form,
    id,
    value: fields[id],
    error: touched[id] || submitted ? found[id] : undefined,
    valid: Boolean(touched[id]) && Boolean(fields[id].trim()) && !found[id],
  });

  /** The value and handlers for the input or select itself. */
  const input = (id: keyof F & string) => ({
    value: fields[id],
    onChange: (e: { target: { value: string } }) => setFields((f) => ({ ...f, [id]: e.target.value })),
    onBlur: () => setTouched((t) => ({ ...t, [id]: true })),
  });

  async function onSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (inFlight.current) return;
    setSubmitted(true);
    const firstBad = order.find((k) => found[k]);
    if (firstBad) {
      formRef.current?.querySelector<HTMLElement>(`#${form}-${firstBad}`)?.focus();
      return;
    }
    inFlight.current = true;
    setStatus({ kind: "sending" });
    const honeypot = (formRef.current?.elements.namedItem("_hp") as HTMLInputElement | null)?.value ?? "";
    const result = await submit(fields, honeypot);
    inFlight.current = false;
    if (result.ok) {
      trackLead();
      setStatus({ kind: "sent" });
      requestAnimationFrame(() => doneRef.current?.focus());
    } else {
      setStatus({ kind: "error", message: result.message });
    }
  }

  return { fields, field, input, status, sending: status.kind === "sending", formRef, doneRef, onSubmit };
}
