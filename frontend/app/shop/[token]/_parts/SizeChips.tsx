"use client";

import { useState } from "react";
import type { ProductOption } from "@/lib/shopApi";

// Size and colour chips for a product. A sold-out size stays tappable but greyed, so the customer can
// pick it and ask to be told when it's back. A size that doesn't exist in the chosen colour is disabled.

const soldOut = (o: ProductOption) => o.available === 0;
const unique = (xs: (string | null)[]) => xs.filter((x, i): x is string => !!x && xs.indexOf(x) === i);

export function SizeChips({ options, value, onChange, nudge }: {
  options: ProductOption[];
  value: string | null;
  onChange: (variantId: string | null) => void;
  /** Shown under the chips when the customer tried to add without picking. */
  nudge?: string | null;
}) {
  const picked = options.find((o) => o.variant_id === value) ?? null;
  const colours = unique(options.map((o) => o.colour));
  const sizes = unique(options.map((o) => o.size));
  const [colour, setColour] = useState<string | null>(picked?.colour ?? (colours.length === 1 ? colours[0] : null));

  // Neither axis named (odd data): one chip per option.
  if (!colours.length && !sizes.length) {
    return (
      <Group label="Option" nudge={nudge}>
        {options.map((o, i) => (
          <Chip key={o.variant_id} on={value === o.variant_id} out={soldOut(o)} onClick={() => onChange(o.variant_id)}>
            Option {i + 1}
          </Chip>
        ))}
      </Group>
    );
  }

  function pickColour(c: string) {
    setColour(c);
    const inColour = options.filter((o) => o.colour === c);
    const keep = picked?.size ? inColour.find((o) => o.size === picked.size) : undefined;
    if (keep) onChange(keep.variant_id);
    else if (!sizes.length || inColour.length === 1) onChange(inColour[0]?.variant_id ?? null);
    else onChange(null);
  }

  function pickSize(s: string) {
    const matches = options.filter((o) => o.size === s && (!colours.length || !colour || o.colour === colour));
    const best = matches.find((o) => !soldOut(o)) ?? matches[0];
    if (!best) return;
    if (best.colour) setColour(best.colour);
    onChange(best.variant_id);
  }

  return (
    <div className="space-y-4">
      {colours.length > 0 && (
        <Group label="Colour" value={colour} nudge={sizes.length ? null : nudge}>
          {colours.map((c) => {
            const all = options.filter((o) => o.colour === c);
            return (
              <Chip key={c} on={colour === c} out={all.every(soldOut)} onClick={() => pickColour(c)}>{c}</Chip>
            );
          })}
        </Group>
      )}
      {sizes.length > 0 && (
        <Group label="Size" value={picked?.size ?? null} nudge={nudge}>
          {sizes.map((s) => {
            const matches = options.filter((o) => o.size === s && (!colours.length || !colour || o.colour === colour));
            return (
              <Chip key={s} on={picked?.size === s} out={matches.length > 0 && matches.every(soldOut)} disabled={!matches.length} onClick={() => pickSize(s)}>
                {s}
              </Chip>
            );
          })}
        </Group>
      )}
    </div>
  );
}

function Group({ label, value, nudge, children }: { label: string; value?: string | null; nudge?: string | null; children: React.ReactNode }) {
  return (
    <div role="radiogroup" aria-label={label}>
      <p className="mb-2 text-[11px] font-bold uppercase tracking-[.06em] text-[#5F6A66]">
        {label}{value ? <span className="ml-1.5 normal-case tracking-normal text-[#13201C]">{value}</span> : null}
      </p>
      <div className="flex flex-wrap gap-2">{children}</div>
      {nudge ? <p className="mt-2 text-[13px] font-semibold text-[#A1321F]" role="alert">{nudge}</p> : null}
    </div>
  );
}

function Chip({ on, out, disabled, onClick, children }: {
  on: boolean; out: boolean; disabled?: boolean; onClick: () => void; children: React.ReactNode;
}) {
  const look = disabled
    ? "cursor-not-allowed border-[#E6E9E8] text-[#C5CCCA]"
    : on
      ? out
        ? "border-[#5F6A66] bg-[#F1F4F3] text-[#5F6A66] line-through"
        : "border-[#0E5E52] bg-[#E3F1EE] text-[#0E5E52] ring-1 ring-[#0E5E52]"
      : out
        ? "border-dashed border-[#C9D0CD] text-[#A9B0AD] line-through"
        : "border-[#CBD2CF] text-[#13201C] active:bg-[#F1F4F3]";
  return (
    <button
      type="button"
      role="radio"
      aria-checked={on}
      disabled={disabled}
      onClick={onClick}
      className={`h-10 min-w-[2.75rem] rounded-xl border px-3.5 text-[14px] font-semibold transition ${look}`}
    >
      {children}
    </button>
  );
}
