"use client";
import { cn } from "@/lib/utils";

/* Small form pieces the AI screens share: a text box with a letter counter, and a list of radio choices. */

export const AI_INPUT = "mt-1.5 w-full rounded-xl border-0 bg-surface-low px-4 py-3 font-body text-sm text-on-surface outline-none focus:ring-2 focus:ring-primary disabled:opacity-60";

/** A text box (one line when rows is 1) with "123 / 300" under it. The counter turns amber near the limit. */
export function CountedField(p: {
  id: string;
  label: string;
  help?: string;
  value: string;
  onChange: (v: string) => void;
  max: number;
  rows?: number;
  placeholder?: string;
  disabled?: boolean;
}) {
  const near = p.value.length >= p.max * 0.9;
  const rows = p.rows ?? 1;
  return (
    <div className="mt-4 first:mt-0">
      <label htmlFor={p.id} className="block font-label text-sm font-semibold text-on-surface">{p.label}</label>
      {p.help && <p id={`${p.id}-help`} className="font-body text-xs text-gray-500">{p.help}</p>}
      {rows > 1 ? (
        <textarea
          id={p.id}
          value={p.value}
          onChange={(e) => p.onChange(e.target.value)}
          maxLength={p.max}
          rows={rows}
          placeholder={p.placeholder}
          disabled={p.disabled}
          aria-describedby={p.help ? `${p.id}-help` : undefined}
          className={cn(AI_INPUT, "resize-y")}
        />
      ) : (
        <input
          id={p.id}
          value={p.value}
          onChange={(e) => p.onChange(e.target.value)}
          maxLength={p.max}
          placeholder={p.placeholder}
          disabled={p.disabled}
          aria-describedby={p.help ? `${p.id}-help` : undefined}
          className={AI_INPUT}
        />
      )}
      <p className={cn("mt-1 text-right font-body text-xs", near ? "font-semibold text-amber-700" : "text-gray-400")} aria-live="polite">
        {p.value.length.toLocaleString("en-IN")} / {p.max.toLocaleString("en-IN")}
      </p>
    </div>
  );
}

export type RadioOption<T extends string> = {
  value: T;
  label: string;
  help: string;
  /** Greyed out and not pickable. The help line then says why. */
  off?: boolean;
};

/** A vertical list of radio cards, in the same look as the "When someone presses 1" choice. */
export function RadioList<T extends string>(p: {
  name: string;
  legend: string;
  value: T;
  onChange: (v: T) => void;
  options: RadioOption<T>[];
  disabled?: boolean;
  /** Two columns on wide screens, for short lists. */
  columns?: boolean;
}) {
  return (
    <fieldset className="mt-5 first:mt-0" disabled={p.disabled}>
      <legend className="font-label text-sm font-semibold text-on-surface">{p.legend}</legend>
      <div className={cn("mt-2 grid gap-2", p.columns && "sm:grid-cols-2")}>
        {p.options.map((o) => {
          const checked = p.value === o.value;
          return (
            <label
              key={o.value}
              className={cn(
                "flex items-start gap-3 rounded-xl border px-4 py-3 transition-colors",
                checked ? "border-primary bg-primary-50" : "border-gray-200",
                o.off || p.disabled ? "cursor-not-allowed opacity-60" : "cursor-pointer hover:bg-surface-low",
              )}
            >
              <input
                type="radio"
                name={p.name}
                value={o.value}
                checked={checked}
                disabled={o.off}
                onChange={() => p.onChange(o.value)}
                className="mt-1 h-4 w-4 shrink-0 accent-primary"
              />
              <span className="min-w-0">
                <span className="block font-label text-sm font-semibold text-on-surface">{o.label}</span>
                <span className="block font-body text-xs text-gray-500">{o.help}</span>
              </span>
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}
