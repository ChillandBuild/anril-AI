import type { PickerOption, PresetEntry } from "@/lib/agentConfigApi";
import type { SelectOption } from "@/components/ui/Select";

/** Small pure rules for picking an agent's memory engine, memory writer and reply model. */

export interface Picks {
  memory_engine_id: string;
  memory_writer_model_id: string;
  reply_model_id: string;
}

export const EMPTY_PICKS: Picks = { memory_engine_id: "", memory_writer_model_id: "", reply_model_id: "" };

export interface PickerLists {
  engines: PickerOption[];
  writers: PickerOption[];
  replyModels: PickerOption[];
}

const REFUSAL_FIELD: Record<string, keyof Picks> = {
  memory_engine_required: "memory_engine_id",
  memory_writer_required: "memory_writer_model_id",
  memory_writer_not_allowed: "memory_writer_model_id",
  reply_model_required: "reply_model_id",
};

/** The picker a refused create belongs next to, from the 422's `detail`. Null for any other error. */
export function pickForRefusal(detail: unknown): keyof Picks | null {
  const code = (detail as { code?: unknown } | null | undefined)?.code;
  return typeof code === "string" ? REFUSAL_FIELD[code] ?? null : null;
}

/** The boxes after the person clicks a suggested preset. A greyed or unlisted choice is never filled in. */
export function presetPicks(preset: PresetEntry, lists: PickerLists, current: Picks): Picks {
  const pick = (id: string | null, options: PickerOption[], kept: string) =>
    id && options.some((o) => o.id === id && !o.disabled) ? id : kept;
  return {
    memory_engine_id: pick(preset.engine, lists.engines, current.memory_engine_id),
    memory_writer_model_id: pick(preset.writer_model_id, lists.writers, current.memory_writer_model_id),
    reply_model_id: pick(preset.reply_model_id, lists.replyModels, current.reply_model_id),
  };
}

/** Runs `work` unless it is already running, so a double-click never creates twice. */
export async function createOnce(lock: { current: boolean }, work: () => Promise<void>): Promise<void> {
  if (lock.current) return;
  lock.current = true;
  try {
    await work();
  } finally {
    lock.current = false;
  }
}

/** Dropdown rows. A saved pick that is no longer listed stays, so the box never shows another model. */
export function pickerSelectOptions(options: PickerOption[], saved?: { id: string; name: string } | null): SelectOption[] {
  const rows: SelectOption[] = options.map((o) => ({
    value: o.id,
    label: o.reason ? `${o.name} (${o.reason})` : o.name,
    disabled: o.disabled,
  }));
  if (saved?.id && !options.some((o) => o.id === saved.id)) {
    rows.push({ value: saved.id, label: `${saved.name} (not available)`, disabled: true });
  }
  return rows;
}

/**
 * "New character", as it has always worked: a name and Draft. A business on the new memory system is refused
 * with a `*_required` code and nothing saved, which is how the screen knows to ask for the three picks (null).
 */
export async function createDraft<T>(
  create: (body: { name: string; status: "draft" }) => Promise<T>,
  name: string,
): Promise<T | null> {
  try {
    return await create({ name, status: "draft" });
  } catch (err) {
    if (pickForRefusal((err as { detail?: unknown }).detail)) return null;
    throw err;
  }
}

/** Split writers need all of them picked before a save. */
export function specialisedWriterMissing(mode: string, writers: object | null | undefined): boolean {
  return mode === "specialised" && (!writers || Object.values(writers).some((id) => !id));
}
