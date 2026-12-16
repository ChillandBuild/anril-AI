import { apiFetch, getAuthHeaders } from "@/lib/api";

// Catalogue > Online shop tab. Backend: app/routes/shop.py (rules in app/services/shop_settings.py).

export interface ShopSettings {
  enabled: boolean;
  banner_url: string | null;
  categories: string[];
  return_policy: string;
  delivery_charge_paise: number;
  free_above_paise: number | null;
  arrives_min_days: number;
  arrives_max_days: number;
  cod_enabled: boolean;
  cod_charge_paise: number;
  cod_max_paise: number | null;
  /** When the three-button WhatsApp menu goes out: a new customer's first message, or every plain "Hi". */
  welcome_on: WelcomeOn;
  pickup_enabled: boolean;
  pickup_address: string;
  /** The business accepts each order before the customer pays; no answer in accept_wait_minutes cancels it. */
  accept_first: boolean;
  accept_wait_minutes: number;
}

/** The waits the page offers, in minutes: 15 minutes to 24 hours (the backend refuses anything outside). */
export const ACCEPT_WAITS: { minutes: number; label: string }[] = [
  { minutes: 15, label: "15 minutes" }, { minutes: 30, label: "30 minutes" }, { minutes: 60, label: "1 hour" },
  { minutes: 120, label: "2 hours" }, { minutes: 240, label: "4 hours" }, { minutes: 480, label: "8 hours" },
  { minutes: 720, label: "12 hours" }, { minutes: 1440, label: "24 hours" },
];
const DEFAULT_WAIT = 120;

export type WelcomeOn = "first_message" | "every_hi";

export interface ShopSettingsView {
  settings: ShopSettings;
  shop_link_example: string;
  categories_available: string[];
  /** Online payments work: Razorpay connected or both keys saved (never the keys). False: only cash on delivery. */
  razorpay_connected: boolean;
  /** WhatsApp's approval of the COD Confirm message: "APPROVED", "PENDING", "MISSING", "REJECTED"…; null when COD is off. */
  cod_confirm_message: string | null;
}

export interface CounterQr {
  /** What the QR image encodes (the /q/<code> page). */
  url: string;
  code: string;
  name: string;
}

const API_URL = process.env.NEXT_PUBLIC_API_URL || "https://aira-ai-5tfr.onrender.com";

export const shopSettingsApi = {
  get: () => apiFetch<ShopSettingsView>("/api/v1/shop/settings"),
  save: (settings: ShopSettings) =>
    apiFetch<ShopSettings>("/api/v1/shop/settings", { method: "PUT", body: JSON.stringify(settings) }),
  uploadBanner: async (file: File): Promise<{ url: string }> => {
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch(`${API_URL}/api/v1/shop/banner`, { method: "POST", body: fd, headers: await getAuthHeaders() });
    if (!res.ok) {
      const err = await res.json().catch(() => null);
      throw new Error(typeof err?.detail === "string" ? err.detail : "Couldn't upload that picture. Try again.");
    }
    return res.json();
  },
  counterQr: () => apiFetch<CounterQr>("/api/v1/shop/qr", { method: "POST" }),
};

/** "60" -> 6000. Blank -> null (the box was left empty). Anything that isn't a plain amount -> NaN. */
export function rupeesToPaise(text: string): number | null {
  const t = text.replace(/[,\s]/g, "");
  if (t === "") return null;
  if (!/^\d+(\.\d{1,2})?$/.test(t)) return Number.NaN;
  return Math.round(Number(t) * 100);
}

export function paiseToRupees(paise: number | null | undefined): string {
  return paise == null ? "" : String(paise / 100);
}

/** What the page edits: money and days as the owner types them. */
export interface ShopForm {
  enabled: boolean;
  bannerUrl: string | null;
  categories: string[];
  returnPolicy: string;
  deliveryCharge: string;
  freeAbove: string;
  minDays: string;
  maxDays: string;
  codEnabled: boolean;
  codCharge: string;
  codMax: string;
  welcomeOn: WelcomeOn;
  pickupEnabled: boolean;
  pickupAddress: string;
  acceptFirst: boolean;
  acceptWaitMinutes: number;
}

export const RETURN_POLICY_MAX = 300;
const MAX_CHARGE_PAISE = 1_000_000;

export function emptyForm(): ShopForm {
  return {
    enabled: false, bannerUrl: null, categories: [], returnPolicy: "", deliveryCharge: "0", freeAbove: "",
    minDays: "3", maxDays: "5", codEnabled: false, codCharge: "0", codMax: "", welcomeOn: "first_message",
    pickupEnabled: false, pickupAddress: "", acceptFirst: false, acceptWaitMinutes: DEFAULT_WAIT,
  };
}

export function formFromSettings(s: ShopSettings): ShopForm {
  return {
    enabled: s.enabled, bannerUrl: s.banner_url, categories: [...s.categories], returnPolicy: s.return_policy,
    deliveryCharge: paiseToRupees(s.delivery_charge_paise), freeAbove: paiseToRupees(s.free_above_paise),
    minDays: String(s.arrives_min_days), maxDays: String(s.arrives_max_days), codEnabled: s.cod_enabled,
    codCharge: paiseToRupees(s.cod_charge_paise), codMax: paiseToRupees(s.cod_max_paise),
    welcomeOn: s.welcome_on === "every_hi" ? "every_hi" : "first_message",
    pickupEnabled: !!s.pickup_enabled, pickupAddress: s.pickup_address ?? "", acceptFirst: !!s.accept_first,
    acceptWaitMinutes: ACCEPT_WAITS.some((w) => w.minutes === s.accept_wait_minutes) ? s.accept_wait_minutes : DEFAULT_WAIT,
  };
}

export function settingsFromForm(f: ShopForm): ShopSettings {
  return {
    enabled: f.enabled, banner_url: f.bannerUrl, categories: f.categories,
    return_policy: f.returnPolicy.trim().slice(0, RETURN_POLICY_MAX),
    delivery_charge_paise: rupeesToPaise(f.deliveryCharge) ?? 0, free_above_paise: rupeesToPaise(f.freeAbove),
    arrives_min_days: Number(f.minDays), arrives_max_days: Number(f.maxDays), cod_enabled: f.codEnabled,
    cod_charge_paise: rupeesToPaise(f.codCharge) ?? 0, cod_max_paise: rupeesToPaise(f.codMax),
    welcome_on: f.welcomeOn,
    pickup_enabled: f.pickupEnabled, pickup_address: f.pickupAddress.trim(), accept_first: f.acceptFirst,
    accept_wait_minutes: f.acceptWaitMinutes,
  };
}

/** The first thing the owner must fix before saving, in plain words; null when all is fine. */
export function validate(f: ShopForm): string | null {
  const money: [string, string, boolean][] = [
    ["Delivery charge", f.deliveryCharge, true], ["Free delivery above", f.freeAbove, false],
    ["Extra charge for cash on delivery", f.codCharge, true], ["Maximum order for cash on delivery", f.codMax, false],
  ];
  for (const [label, text, capped] of money) {
    const paise = rupeesToPaise(text);
    if (paise !== null && Number.isNaN(paise)) return `${label} must be an amount in rupees, like 60.`;
    if (capped && paise !== null && paise > MAX_CHARGE_PAISE) return `${label} cannot be more than ₹10,000.`;
  }
  const lo = Number(f.minDays);
  const hi = Number(f.maxDays);
  for (const [label, n, text] of [["Earliest arrival", lo, f.minDays], ["Latest arrival", hi, f.maxDays]] as const) {
    if (text.trim() === "" || !Number.isInteger(n) || n < 1 || n > 30) return `${label} must be between 1 and 30 days.`;
  }
  if (lo > hi) return "Pick fewer days first: the earliest arrival can't be later than the latest.";
  if (f.pickupEnabled && !f.pickupAddress.trim()) return "Add the pickup address customers should come to.";
  return null;
}
