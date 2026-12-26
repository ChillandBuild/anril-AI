import type {
  ConfigApplied,
  ConfigHistory,
  ConfigHistoryEntry,
  ConfigPrice,
  ConfigReview,
  ConfigReviewRow,
} from "@/lib/configChangesApi";

/** Pure logic for the apply/restore dialog and the settings history, so it can be tested without a browser. */

export type ReviewKind = "apply" | "restore";

export const KEEP_MEMORY_TEXT =
  "These changes will affect new conversations in your connected applications. Existing customer memories will be preserved.";
export const UNKNOWN_SAVE_TEXT = "We could not tell if this was saved. Check the history before trying again.";
export const CHANGED_SINCE_TEXT =
  "Someone changed these settings while you were reviewing. Here is the latest version. Check it and confirm again.";
export const MIGRATION_TEXT =
  "This change needs customer memories to be moved first, so it cannot be applied from here. Use the separate memory move.";

export const dialogTitle = (kind: ReviewKind, name: string) =>
  kind === "apply" ? `Apply changes to ${name}?` : `Restore these settings for ${name}?`;
export const confirmLabel = (kind: ReviewKind) => (kind === "apply" ? "Confirm and apply" : "Confirm and restore");

const usd = (n: number) => {
  const text = n.toFixed(4).replace(/0+$/, "");
  const [whole, cents = ""] = text.split(".");
  return `$${whole}.${cents.padEnd(2, "0")}`;
};

/** 0 is a real price; only null means the catalogue has none. */
export const priceText = (price: ConfigPrice | null) =>
  price === null
    ? "Price not listed"
    : `${usd(price.input_per_million_usd)} in / ${usd(price.output_per_million_usd)} out per million tokens`;

/** Price lines for a changed model row. Engine and embedding rows carry no price. */
export function rowPrices(row: ConfigReviewRow): { current: string; proposed: string } | null {
  if (!row.changed || row.field === "engine" || row.field === "embedding") return null;
  if (row.current_price === null && row.proposed_price === null) {
    return { current: priceText(null), proposed: priceText(null) };
  }
  return { current: priceText(row.current_price), proposed: priceText(row.proposed_price) };
}

export const canConfirm = (review: ConfigReview) => review.can_apply && !review.migration_needed;

export type SaveError = { kind: "changed" | "refused" | "unknown"; message: string };

/**
 * What a failed save means. Only a 4xx answer proves nothing was saved; no status
 * (network, timeout, gateway) or a 5xx could have happened after the write.
 */
export function saveErrorMeaning(error: unknown): SaveError {
  const e = (error ?? {}) as { status?: unknown; detail?: unknown; message?: unknown };
  const code = (e.detail as { code?: unknown } | null | undefined)?.code;
  if (code === "config_changed") return { kind: "changed", message: CHANGED_SINCE_TEXT };
  if (typeof e.status === "number" && e.status >= 400 && e.status < 500 && e.status !== 408) {
    const said = typeof e.message === "string" && e.message ? e.message : "The change was not accepted.";
    return { kind: "refused", message: `${said} The live settings are unchanged.` };
  }
  // A server error did answer: show what it said, but the save may still have happened.
  if (typeof e.status === "number" && e.status >= 500 && typeof e.message === "string" && e.message) {
    return { kind: "unknown", message: `${e.message.replace(/\.$/, "")}. ${UNKNOWN_SAVE_TEXT}` };
  }
  return { kind: "unknown", message: UNKNOWN_SAVE_TEXT };
}

export interface ReviewState {
  phase: "loading" | "failed" | "ready" | "saving";
  review: ConfigReview | null;
  /** Load failure, or what a failed save meant. */
  error: string;
}

export const START_REVIEW: ReviewState = { phase: "loading", review: null, error: "" };

/**
 * The dialog's steps. `load` never saves; `confirm` runs only from `submit()`.
 * The lock is set before any await, so two clicks in the same tick send one request.
 */
export function createReviewController(deps: {
  load: () => Promise<ConfigReview>;
  confirm: (review: ConfigReview) => Promise<ConfigApplied>;
  onState: (state: ReviewState) => void;
  onDone: (applied: ConfigApplied) => void;
}) {
  let state = START_REVIEW;
  let locked = false;
  let turn = 0;
  const set = (next: ReviewState) => {
    state = next;
    deps.onState(next);
  };

  const reload = async (note = "") => {
    const mine = ++turn;
    set({ phase: "loading", review: null, error: note });
    try {
      const review = await deps.load();
      if (mine === turn) set({ phase: "ready", review, error: note });
    } catch (e) {
      if (mine === turn) set({ phase: "failed", review: null, error: (e as Error).message || "Could not load the changes." });
    }
  };

  const submit = async () => {
    const { review, phase } = state;
    if (locked || phase !== "ready" || !review || !canConfirm(review)) return;
    locked = true;
    set({ phase: "saving", review, error: "" });
    try {
      const applied = await deps.confirm(review);
      deps.onDone(applied); // stays locked: this dialog has done its one save
    } catch (e) {
      const meaning = saveErrorMeaning(e);
      if (meaning.kind === "changed") await reload(meaning.message);
      else set({ phase: "ready", review, error: meaning.message });
      locked = false;
    }
  };

  return { reload, submit, saving: () => state.phase === "saving" };
}

export const sortEntries = (entries: ConfigHistoryEntry[]) => [...entries].sort((a, b) => b.version - a.version);

export const restoredText = (version: number) => `Restored. Version ${version} is live now.`;

export interface HistoryState {
  history: ConfigHistory | null;
  loading: boolean;
  error: string;
}

export const START_HISTORY: HistoryState = { history: null, loading: true, error: "" };

/** Loads the history; a slow older answer never overwrites a newer one. */
export function createHistoryLoader(load: () => Promise<ConfigHistory>, onState: (state: HistoryState) => void) {
  let turn = 0;
  let history: ConfigHistory | null = null;
  return async () => {
    const mine = ++turn;
    onState({ history, loading: true, error: "" });
    try {
      const next = await load();
      if (mine !== turn) return;
      history = next;
      onState({ history, loading: false, error: "" });
    } catch (e) {
      if (mine === turn) onState({ history, loading: false, error: (e as Error).message || "Could not load the history." });
    }
  };
}
