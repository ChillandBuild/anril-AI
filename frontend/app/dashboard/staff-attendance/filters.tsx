"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import { Select } from "@/components/ui/Select";
import { Field } from "./parts";

/* The filters of the screens: they live in the address, so a link (from WhatsApp, another screen) opens the same view. */

type Changes = Record<string, string | number | null>;

export function useFilters() {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const address = params.toString();
  const latest = useRef(address); // two quick changes: the second must not undo the first, which is still on its way
  useEffect(() => {
    latest.current = address;
  }, [address]);

  const set = useCallback(
    (changes: Changes) => {
      const next = new URLSearchParams(latest.current);
      for (const [key, value] of Object.entries(changes)) {
        if (value === null || value === "") next.delete(key);
        else next.set(key, String(value));
      }
      latest.current = next.toString();
      router.replace(latest.current ? `${pathname}?${latest.current}` : pathname, { scroll: false });
    },
    [pathname, router],
  );

  return { get: (key: string) => params.get(key) ?? "", set };
}

const WHOLE = { date: /^20\d\d-\d\d-\d\d$/, month: /^20\d\d-(0[1-9]|1[0-2])$/ };

/** A day or month that is used as soon as it is whole. A half typed one (year 0002) waits, an emptied one comes back. */
export function DateInput({ label, value, onPick, type = "date", max }: {
  label: string; value: string; onPick: (value: string) => void; type?: "date" | "month"; max?: string;
}) {
  const [typed, setTyped] = useState(value);
  useEffect(() => setTyped(value), [value]);
  return (
    <Field label={label}>
      <input
        type={type}
        className="input min-h-10 w-44"
        value={typed}
        max={max}
        onChange={(e) => {
          setTyped(e.target.value);
          if (WHOLE[type].test(e.target.value)) onPick(e.target.value);
        }}
        onBlur={() => !WHOLE[type].test(typed) && setTyped(value)}
      />
    </Field>
  );
}

/** A week or a month to show. Typed first, then "Show": a half-typed date must not reload the screen. */
interface Period {
  type: "date" | "month";
  label: string;
  value: string;
  max?: string;
  onPick: (value: string) => void;
}

export function PickPeriod(props: Period) {
  return <PeriodForm key={props.value} {...props} />;
}

function PeriodForm({ type, label, value, max, onPick }: Period) {
  const [draft, setDraft] = useState(value);
  return (
    <form
      className="flex items-end gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        if (draft && draft !== value) onPick(draft);
      }}
    >
      <Field label={label}>
        <input type={type} className="input min-h-10" value={draft} max={max} required onChange={(e) => setDraft(e.target.value)} />
      </Field>
      <button type="submit" className="btn-secondary min-h-10">Show</button>
    </form>
  );
}

/** Nothing when the company has no teams. A picked team that is not in the list (another office) can still be seen and changed. */
export function TeamSelect({ teams, value, onChange, name = "Team" }: {
  teams: string[]; value: string; onChange: (team: string) => void; name?: string;
}) {
  const names = value && !teams.includes(value) ? [value, ...teams] : teams;
  if (!names.length) return null;
  return (
    <Field label="Team">
      <Select
        aria-label={name}
        className="w-44"
        value={value}
        onChange={onChange}
        options={[{ value: "", label: "All teams" }, ...names.map((name) => ({ value: name, label: name }))]}
      />
    </Field>
  );
}

/** While older data is on screen: the new is on its way, or could not be loaded. */
export function Updating({ loading, error, onRetry }: { loading: boolean; error: string | null; onRetry: () => void }) {
  if (loading) {
    return <span className="flex min-h-10 items-center gap-2 text-sm text-ink-muted"><Loader2 size={14} className="animate-spin" aria-hidden /> Updating</span>;
  }
  if (!error) return null;
  return (
    <p role="alert" className="flex min-h-10 flex-wrap items-center gap-2 text-sm text-danger">
      This page may be out of date. {error}
      <button type="button" className="btn-ghost" onClick={onRetry}>Try again</button>
    </p>
  );
}
