import type { Option } from "../forms";

export type Limits = Record<string, { min: number; max: number; step: number }>;

export interface SettingsData {
  values: Record<string, string | number>;
  switches: { key: string; label: string; note: string; on: boolean }[];
  limits: Limits;
  keep_selfie_days: Option[];
  two_level: Option[];
  weekly_off_text: string;
  drive: { configured: boolean; connected: boolean; email: string };
  templates: { rows: { name: string; label: string; state: "ok" | "wait" | "bad"; reason: string }[]; checked: string; error: string };
}
