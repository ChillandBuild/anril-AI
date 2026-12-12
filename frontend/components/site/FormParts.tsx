import type { ReactNode, Ref } from "react";
import s from "./Demo.module.css";

// The pieces the public site's forms share (DemoForm, AuditForm). `form` prefixes the ids, because
// both forms can be on one page.

type FieldProps = {
  form: string;
  id: string;
  label: string;
  value: string;
  error?: string;
  valid: boolean;
  /** Selects always show a value, so their label stays lifted. */
  lifted?: boolean;
  children: (a11y: { id: string; name: string; "aria-invalid": boolean; "aria-describedby"?: string }) => ReactNode;
};

/** A boxed field whose label floats up when the field is focused or filled, with a tick once it is valid. */
export function FormField({ form, id, label, value, error, valid, lifted, children }: FieldProps) {
  const inputId = `${form}-${id}`;
  const errorId = `${inputId}-err`;
  const cls = [s.field, (lifted || value) && s.filled, valid && s.ok].filter(Boolean).join(" ");
  return (
    <div className={cls}>
      {children({ id: inputId, name: id, "aria-invalid": Boolean(error), "aria-describedby": error ? errorId : undefined })}
      <label htmlFor={inputId}>{label}</label>
      {valid && (
        <svg className={s.tick} viewBox="0 0 20 20" width="18" height="18" aria-hidden="true" focusable="false">
          <path d="M4 10.5l4 4 8-9" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      )}
      {error && <p id={errorId} className={s.fieldError}>{error}</p>}
    </div>
  );
}

/** Bots fill this; people never see it. */
export function Honeypot({ form }: { form: string }) {
  return (
    <div className={s.hp} aria-hidden="true">
      <label htmlFor={`${form}-hp`}>Leave this empty</label>
      <input id={`${form}-hp`} name="_hp" tabIndex={-1} autoComplete="off" />
    </div>
  );
}

/** Takes the form's place once it is sent. */
export function FormDone({ title, titleRef, children }: { title: string; titleRef: Ref<HTMLHeadingElement>; children: ReactNode }) {
  return (
    <div className={s.form} role="status">
      <svg className={s.doneIcon} viewBox="0 0 48 48" width="48" height="48" aria-hidden="true" focusable="false">
        <circle cx="24" cy="24" r="21" fill="none" stroke="currentColor" strokeWidth="2.5" />
        <path d="M14 25l7 7 13-15" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      <h3 ref={titleRef} tabIndex={-1} className={s.doneTitle}>{title}</h3>
      <p className={s.doneText}>{children}</p>
    </div>
  );
}
