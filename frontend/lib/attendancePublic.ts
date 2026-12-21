// The staff's own attendance pages, opened from WhatsApp. No login: the token in the link is the key, so this uses plain
// fetch (NOT apiFetch, which attaches a Supabase session). Shapes: backend/app/routes/attendance_public.py.

const API_URL = process.env.NEXT_PUBLIC_API_URL || "https://aira-ai-5tfr.onrender.com";
const BASE = `${API_URL}/api/v1/public/attendance`;

export type Lang = "en" | "ta";

/** Words that are not the API's: for when the API cannot be reached. */
export const NO_SERVER: Record<Lang, string> = {
  en: "Cannot connect. Check your internet and try again.",
  ta: "இணைக்க முடியவில்லை. Internet-ஐ பார்த்து மீண்டும் முயற்சி செய்யுங்கள்.",
};
export const TRY_AGAIN: Record<Lang, string> = { en: "Try again", ta: "மீண்டும் முயற்சி" };
// Not the API's either (it has no words for these yet): its answer to a send never came, and the phone found no GPS fix.
export const LOST: Record<Lang, { title: string; text: string }> = {
  en: {
    title: "What you sent was most likely saved.",
    text: "The answer did not reach this phone. Look on WhatsApp for the confirmation. No message there? Send Hi for a new link.",
  },
  ta: {
    title: "நீங்கள் அனுப்பியது பெரும்பாலும் சேமிக்கப்பட்டது.",
    text: "பதில் இந்த phone-க்கு வரவில்லை. உறுதிப்படுத்தும் message-ஐ WhatsApp-ல் பாருங்கள். Message இல்லையென்றால், புதிய link-க்கு Hi அனுப்புங்கள்.",
  },
};
export const NO_FIX: Record<Lang, string> = {
  en: "📍 Could not find your location. Step outside or near a window, then try again.",
  ta: "📍 உங்கள் location-ஐ கண்டுபிடிக்க முடியவில்லை. வெளியே அல்லது ஜன்னல் அருகே சென்று மீண்டும் முயற்சி செய்யுங்கள்.",
};

/** Nothing to do here: a used or old link, a paused company, leave switched off. */
export interface ClosedPage {
  state: "used" | "expired" | "paused" | "off";
  lang: Lang;
  title: string;
  text: string;
}

export interface CheckLine {
  id: "loc" | "net" | "link" | "selfie";
  icon: string;
  text: string;
}

export interface CheckPage {
  state: "open";
  kind: "in" | "out" | "check";
  lang: Lang;
  title: string;
  name: string;
  company: string;
  selfie: boolean;
  field: boolean;
  checks: CheckLine[];
  texts: Record<
    | "take" | "retake" | "camera" | "locating" | "finding" | "found" | "again" | "allow_location" | "location_ok"
    | "selfie" | "selfie_ok" | "note" | "sending" | "close" | "no_internet" | "wifi" | "send",
    string
  >;
}

export interface PlaceAnswer {
  ok: boolean;
  icon?: string;
  text?: string;
}

/** retry: the link still works, they can correct and send again. */
export interface SendAnswer {
  ok: boolean;
  message: string;
  retry?: boolean;
}

export interface CheckSend {
  photo: string | null;
  lat: number;
  lng: number;
  accuracy: number;
  readings: number;
}

export interface LeavePage {
  state: "open";
  lang: Lang;
  title: string;
  name: string;
  company: string;
  balances: string[];
  types: string[];
  today: string;
  earliest: string;
  texts: Record<
    "year" | "type" | "from" | "to" | "half" | "full" | "first" | "second" | "reason" | "example" | "send" | "close" | "no_internet",
    string
  >;
}

export interface LeaveSend {
  type: string;
  from_day: string;
  to_day: string;
  half: string;
  reason: string;
}

export interface LinkPage {
  state: "ready" | "ended" | "paused";
  lang: Lang;
  title: string;
  hello: string;
  text: string;
  button: string;
}

export type DayKind = "present" | "late" | "absent" | "offwork" | "leave" | "off" | "holiday" | "notyet";

export interface DayCell {
  day: string;
  n: number;
  kind: DayKind | null;
  code: string;
  title: string;
  flag: boolean;
}

export interface MonthGrid {
  title: string;
  weekdays: string[];
  lead: number;
  cells: DayCell[];
  legend: { kind: DayKind | "flag"; label: string }[];
  prev: string;
  next: string | null;
}

export interface DayLine {
  label: string;
  value: string;
  tone: "good" | "warn" | "bad" | "leave" | "holiday" | "";
}

export interface DayMark {
  id: number;
  title: string;
  status: string;
  review: string;
  review_text: string;
  map: string | null;
  where: string;
  checks: string;
  flags: string;
  selfie: boolean;
}

export interface DayDetail {
  title: string;
  lines: DayLine[];
  marks: DayMark[];
  breaks: DayLine[];
  checks: DayLine[];
  requests: DayLine[];
  note: string;
}

interface Waiting {
  id: number;
  status_text: string;
  can_cancel: boolean;
}

export interface Home {
  lang: Lang;
  company: string;
  name: string;
  hello: string;
  note: string;
  month: string;
  day: string | null;
  calendar: MonthGrid;
  detail: DayDetail | null;
  balance: { year: string; rows: { type: string; left: number | null; taken: number }[]; loss_of_pay: string };
  can_apply: boolean;
  leaves: (Waiting & { type: string; dates: string })[];
  requests: (Waiting & { what: string; reason: string })[];
  salary: string | null;
  texts: Record<string, string>;
}

export type ScreenNow =
  | { state: "old" }
  | { state: "off"; company: string; office: string }
  | { state: "on"; company: string; office: string; code: string; svg: string | null; next_in: number; time: string };

/** status 0 = no answer at all. sentence: the API's own words for the person, or "". */
export class PublicApiError extends Error {
  constructor(readonly status: number, readonly sentence = "") {
    super(`attendance ${status}`); // never the address: it holds the token
  }
}

export const sentenceOf = (error: unknown): string => (error instanceof PublicApiError ? error.sentence : "");

/** No answer came (no internet, too slow, the server fell over): what was sent may have been saved all the same. */
export const isLost = (error: unknown) => error instanceof PublicApiError && (error.status === 0 || error.status >= 500);

/** How a link's page ended, asked again after a lost answer: "used" = most likely saved. null = it still works, or no answer. */
export async function endedAs(load: () => Promise<{ state: "open" } | ClosedPage>): Promise<ClosedPage | null> {
  try {
    const now = await load();
    return now.state === "open" ? null : now;
  } catch {
    return null;
  }
}

const FOR_THE_PERSON = [400, 403, 413, 429];

interface Ask {
  method?: "GET" | "POST";
  body?: object;
  session?: string;
  /** Give up after this long: a phone that lost its network can otherwise wait for minutes. */
  waitMs?: number;
}

async function ask<T>(path: string, read: (r: Response) => Promise<T>, { method = "GET", body, session, waitMs = 60_000 }: Ask = {}): Promise<T> {
  const giveUp = new AbortController();
  const timer = setTimeout(() => giveUp.abort(), waitMs);
  try {
    const response = await fetch(`${BASE}${path}`, {
      method,
      headers: { ...(body && { "Content-Type": "application/json" }), ...(session && { "X-Staff-Session": session }) },
      body: body && JSON.stringify(body),
      cache: "no-store",
      credentials: "omit",
      referrerPolicy: "no-referrer",
      signal: giveUp.signal,
    });
    if (response.ok) return await read(response);
    const detail = FOR_THE_PERSON.includes(response.status) ? (await response.json().catch(() => null))?.detail : "";
    throw new PublicApiError(response.status, typeof detail === "string" ? detail : "");
  } catch (error) {
    throw error instanceof PublicApiError ? error : new PublicApiError(0);
  } finally {
    clearTimeout(timer);
  }
}

const json = <T>(path: string, how?: Ask) => ask<T>(path, (r) => r.json() as Promise<T>, how);
const safe = encodeURIComponent;

export const attendance = {
  checkPage: (token: string) => json<CheckPage | ClosedPage>(`/check/${safe(token)}`),
  checkPlace: (token: string, body: Pick<CheckSend, "lat" | "lng" | "accuracy">) =>
    json<PlaceAnswer>(`/check/${safe(token)}/place`, { method: "POST", body }),
  checkSend: (token: string, body: CheckSend) => json<SendAnswer>(`/check/${safe(token)}`, { method: "POST", body }),

  leavePage: (token: string) => json<LeavePage | ClosedPage>(`/leave/${safe(token)}`),
  leaveSend: (token: string, body: LeaveSend) => json<SendAnswer>(`/leave/${safe(token)}`, { method: "POST", body }),

  linkPage: (token: string) => json<LinkPage>(`/me/open/${safe(token)}`),
  openSession: (token: string) => json<{ session: string | null }>(`/me/open/${safe(token)}`, { method: "POST" }),
  home: (session: string, month: string, day: string) => json<Home>(`/me?month=${safe(month)}&day=${safe(day)}`, { session }),
  applyLeave: (session: string) => json<{ url: string }>("/me/leave", { method: "POST", session }),
  cancel: (session: string, what: "leave" | "request", id: number) =>
    json<{ message: string }>(`/me/${what}/${id}/cancel`, { method: "POST", session }),
  selfie: (session: string, markId: number) => ask<Blob>(`/me/selfie/${markId}`, (r) => r.blob(), { session }),

  screen: (token: string) => json<ScreenNow>(`/screen/${safe(token)}`, { waitMs: 15_000 }),
};
