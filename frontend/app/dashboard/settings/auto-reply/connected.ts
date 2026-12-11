import type { AutoReplySource } from "@/lib/api";

export type Field = "ai" | "template";
export type Flags = Record<string, Partial<Record<Field, boolean>>>;

export const CONNECT_CHANNELS_HREF = "/dashboard/settings/connect-channels";

function flagOn(flags: Flags, key: string, field: Field): boolean {
  return flags[key]?.[field] !== false;
}

/** An unconnected row shows OFF and can't be switched. Its stored choice is untouched, so it comes back after connecting. */
export function switchState(flags: Flags, source: AutoReplySource, field: Field, masterOn: boolean, locked = false) {
  if (!source.connected) return { on: false, disabled: true };
  return { on: flagOn(flags, source.key, field), disabled: locked || !masterOn };
}

/** Rows the owner switched off. A row that isn't connected is not "switched off". */
export function countOffRows(sources: AutoReplySource[], flags: Flags): number {
  return sources.filter(
    (s) => s.connected && ((s.ai && !flagOn(flags, s.key, "ai")) || (s.template && !flagOn(flags, s.key, "template"))),
  ).length;
}
