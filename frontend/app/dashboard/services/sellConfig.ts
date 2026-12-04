import type { WaFormLanguage } from "@/lib/api";
import type { IntakePackage } from "./packageNodeEdits";

export type FieldType = "text" | "date" | "choice";

export interface IntakeField {
  key: string;
  label: string;
  type: FieldType;
  options?: string[];
}

// Everything Aira sells and collects in WhatsApp, in one config: this used to be
// split across a "Packages" page and a separate "Paid Intake" panel, which could
// save independently of each other and drift out of sync. `trigger_description`
// and `offer_message` are deliberately absent here -- they're dead fields (only
// the bypassed legacy route_intake ever read them); the backend still accepts
// them on PATCH for backward compatibility, we just never send them.
export interface SellConfig {
  enabled: boolean;
  packages: IntakePackage[];
  fields: IntakeField[];
  service_noun: string;
  gst_percent: number;
  collect_with: CollectWith;
  /** The WhatsApp Form's language and every word it shows (only edits are stored). */
  form_texts: { language: WaFormLanguage; texts: Record<string, string> };
}

export type CollectWith = "chat" | "form";

function toFormTexts(raw: unknown): SellConfig["form_texts"] {
  const value = (raw ?? {}) as { language?: string; texts?: Record<string, string> };
  const language = value.language === "ta" || value.language === "tanglish" ? value.language : "en";
  return { language, texts: { ...(value.texts ?? {}) } };
}

export function toSellConfig(data: Record<string, unknown>): SellConfig {
  return {
    enabled: !!data.enabled,
    packages: (data.packages as IntakePackage[] | undefined) ?? [],
    fields: (data.fields as IntakeField[] | undefined) ?? [],
    service_noun: (data.service_noun as string | undefined) ?? "consultation",
    gst_percent: Number(data.gst_percent) || 0,
    collect_with: data.collect_with === "form" ? "form" : "chat",
    form_texts: toFormTexts(data.form_texts),
  };
}

