"use client";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { History, MessageCircle, Smartphone } from "lucide-react";
import { API_URL, getAuthHeaders } from "@/lib/api";
import { relTime } from "@/lib/operator";
import { formatDate } from "@/lib/utils";
import { AiraLoader } from "@/components/AiraLoader";
import { ConfirmModal } from "@/components/ConfirmModal";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import { SettingsSection } from "./SettingsSection";

type Phone = { id: string; ends: string; since: string | null; last_used: string | null };
type Recent = { id: string; status: "done" | "undone" | "failed"; result: string | null; created_at: string };
type Status = {
  on: boolean;
  mode?: "menus" | "ai";
  number?: string | null;
  connected?: Phone | null;
  waiting?: Phone | null;
  recent?: Recent[];
  /** All 3 alert templates approved. They go in from Templates › Set up templates only. */
  alerts_approved?: boolean;
};
type Start = { text: string; number: string; link: string; minutes: number };
type ApiError = Error & { status?: number };

const FOCUS = "focus:outline-none focus-visible:ring-2 focus-visible:ring-primary/40";
const BUTTON = `rounded-xl border border-border bg-white px-3.5 py-2 font-label text-sm font-semibold text-ink-secondary transition-colors hover:bg-surface-mid disabled:opacity-50 ${FOCUS}`;
const POLL_MS = 4000;

const RECENT_TAG: Record<Recent["status"], { label: string; className: string }> = {
  done: { label: "Done", className: "bg-emerald-50 text-emerald-800" },
  undone: { label: "Undone", className: "bg-surface-mid text-ink-secondary" },
  failed: { label: "Not done", className: "bg-red-50 text-danger" },
};

const EXAMPLES = [
  ["who is waiting", "shows the customers who need a reply"],
  ["reply to Lakshmi: your parcel goes today", "sends it after you say Yes"],
  ["chicken biryani over, parotta now 25", "marks one sold out and changes the other's price"],
  ["how many leads this week?", "answers from your reports"],
  ["menu", "lets you tap instead of typing: Orders, Stock & prices, Chats, Reports"],
] as const;

// Menus mode (set by the Anril team): taps only, so the steps are what to tap, not what to type.
const MENU_STEPS = [
  ["menu", "shows what you can do: Orders, Stock & prices, Chats, Reports"],
  ["Stock & prices › Change a price › Parotta › 25", "changes the price after you say Yes"],
  ["Orders › Mark ready", "tells the customer their order is ready"],
  ["Chats › Reply to a customer", "sends your own words after you say Yes"],
] as const;

async function call<T>(path: string, method: "GET" | "POST" = "GET", body?: unknown): Promise<T> {
  const auth = await getAuthHeaders();
  const res = await fetch(`${API_URL}/api/v1/owner-whatsapp${path}`, {
    method,
    headers: { "Content-Type": "application/json", ...auth },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    const error = new Error(typeof data?.detail === "string" ? data.detail : "Something went wrong. Try again.") as ApiError;
    error.status = res.status;
    throw error;
  }
  return res.json();
}

/** The 3 alert templates are sent for approval from Templates › Set up templates only. */
export function AlertsNotApprovedNote({ canTemplates }: { canTemplates: boolean }) {
  return (
    <p role="status" className="mt-4 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 font-body text-xs text-amber-800">
      Alerts reach your WhatsApp only after you message Anril, until WhatsApp approves 3 alert messages.{" "}
      {canTemplates ? (
        <Link href="/dashboard/templates/setup?focus=owner_customer_waiting" className="font-semibold underline">
          Set up in Templates →
        </Link>
      ) : (
        "Ask the owner to set them up in Templates."
      )}
    </p>
  );
}

export function OwnerWhatsappPanel() {
  const { role, permissions } = useAuthRole();
  const [data, setData] = useState<Status | null>(null);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error" | "not_owner">("loading");
  const [code, setCode] = useState<(Start & { until: number }) | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmOff, setConfirmOff] = useState(false);
  const [notice, setNotice] = useState<{ tone: "ok" | "warn"; text: string } | null>(null);
  const waitingId = data?.waiting?.id;
  // A phone that was already waiting when a new code was made is not the one this code connects.
  const ignored = useRef<string | undefined>(undefined);

  const load = useCallback(async (quiet = false) => {
    try {
      setData(await call<Status>("/status"));
      setLoadState("ready");
    } catch (e) {
      if (quiet) return; // the next check tries again
      setLoadState((e as ApiError).status === 403 ? "not_owner" : "error");
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const waiting = waitingId && waitingId !== ignored.current ? data?.waiting : null;
  const polling = code !== null && !waiting;
  useEffect(() => {
    if (!polling) return;
    const timer = setInterval(() => {
      if (code && Date.now() > code.until) {
        setCode(null);
        setNotice({ tone: "warn", text: "That code ran out. Press Connect my WhatsApp for a new one." });
        return;
      }
      load(true);
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [polling, code, load]);

  async function run(work: () => Promise<void>) {
    setBusy(true);
    setNotice(null);
    try {
      await work();
    } catch (e) {
      setNotice({ tone: "warn", text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  const start = () => run(async () => {
    const made = await call<Start>("/start", "POST");
    ignored.current = data?.waiting?.id;
    setCode({ ...made, until: Date.now() + made.minutes * 60_000 });
  });

  const confirm = (phone: Phone) => run(async () => {
    const res = await call<{ connected: Phone }>("/confirm", "POST", { id: phone.id });
    setCode(null);
    setNotice({ tone: "ok", text: `Connected. Anril has sent a welcome message to the number ending ${res.connected.ends}.` });
    await load(true);
  });

  const reject = () => run(async () => {
    await call("/reject", "POST");
    setCode(null);
    setNotice({ tone: "ok", text: "Okay, that phone was not connected." });
    await load(true);
  });

  const disconnect = (text: string) => run(async () => {
    await call("/disconnect", "POST");
    setConfirmOff(false);
    setCode(null);
    setNotice({ tone: "ok", text });
    await load(true);
  }).then(() => setConfirmOff(false));

  if (loadState === "loading") return <AiraLoader inline className="min-h-[200px]" />;
  if (loadState === "not_owner") {
    return (
      <Plain title="Your role doesn't include this">
        Ask the owner to turn on “Use Anril in WhatsApp” for your role in Settings › Team &amp; roles.
      </Plain>
    );
  }
  if (loadState === "error" || !data) {
    return (
      <div className="flex min-h-[200px] flex-col items-center justify-center gap-3 text-center">
        <p className="font-body text-sm text-ink-muted">Couldn&apos;t load this page.</p>
        <button type="button" onClick={() => { setLoadState("loading"); load(); }} className="btn-primary px-5 py-2 text-sm">
          Retry
        </button>
      </div>
    );
  }
  if (!data.on) {
    return (
      <Plain title="Not switched on for your account">
        Ask your Anril account manager to switch on Anril in WhatsApp. Nothing else is needed from you.
      </Plain>
    );
  }

  if (!data.number) {
    return (
      <Plain title="Connect a WhatsApp number first">
        Your team writes to your business&apos;s own WhatsApp number. Connect one in Numbers, then come back here.
      </Plain>
    );
  }

  const connected = data.connected ?? null;
  const canTemplates = role === "owner" || permissions.includes("templates.manage");
  const onMenus = data.mode === "menus";

  return (
    <div className="space-y-4">
      {notice && (
        <div
          role={notice.tone === "warn" ? "alert" : "status"}
          className={`rounded-xl border px-3.5 py-2.5 font-body text-sm ${
            notice.tone === "warn" ? "border-amber-200 bg-amber-50 text-amber-800" : "border-emerald-200 bg-emerald-50 text-emerald-800"
          }`}
        >
          {notice.text}
        </div>
      )}

      <SettingsSection
        id="owner-whatsapp-phone"
        icon={Smartphone}
        accent="emerald"
        title="Your phone"
        description={`Write to your business number, +${data.number}. Anril messages this phone when a customer needs you, and does what you ${onMenus ? "tap" : "type"} after you say Yes. Customers who write to that number still get your normal replies.`}
        status={{ label: connected ? "Connected" : "Not connected", tone: connected ? "on" : "off" }}
      >
        {waiting ? (
          <div>
            <p className="font-body text-sm text-ink">
              Is <b>the number ending {waiting.ends}</b> your phone?
            </p>
            <p className="mt-1 font-body text-xs text-ink-muted">
              It will be able to do what your role allows, such as changing prices or messaging your customers.
              {connected && ` It replaces the phone ending ${connected.ends}.`}
            </p>
            <div className="mt-4 flex flex-wrap gap-3">
              <button type="button" disabled={busy} onClick={() => confirm(waiting)} className="btn-primary px-4 py-2 text-sm disabled:opacity-50">
                Yes, connect it
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={reject}
                className={BUTTON}
              >
                No, not mine
              </button>
            </div>
          </div>
        ) : code ? (
          <div>
            <ol className="list-decimal space-y-3 pl-5 font-body text-sm text-ink-secondary">
              <li>
                On your phone, send this message on WhatsApp to your business number (+{code.number}):
                <code className="mt-1.5 block rounded-xl border border-border bg-surface-subtle px-3 py-2 font-mono text-sm text-ink">
                  {code.text}
                </code>
              </li>
              <li>Come back here and confirm your number.</li>
            </ol>
            <div className="mt-4 flex flex-wrap items-center gap-3">
              <a href={code.link} target="_blank" rel="noreferrer" className="btn-primary px-4 py-2 text-sm">
                Open WhatsApp
              </a>
              <button type="button" onClick={() => setCode(null)} className={BUTTON}>
                Cancel
              </button>
            </div>
            <p role="status" className="mt-3 font-body text-xs text-ink-muted">
              Waiting for your message… The code works once, for {code.minutes} minutes.
            </p>
          </div>
        ) : connected ? (
          <div>
            <p className="font-body text-sm text-ink-secondary">
              The number ending <b className="text-ink">{connected.ends}</b>
              {connected.since && ` · connected ${formatDate(new Date(connected.since), { short: true })}`}
              {connected.last_used && ` · last used ${relTime(connected.last_used)}`}
            </p>
            <div className="mt-4 flex flex-wrap items-center gap-3">
              <button type="button" onClick={start} disabled={busy} className={BUTTON}>
                Change phone
              </button>
              <button
                type="button"
                onClick={() => setConfirmOff(true)}
                disabled={busy}
                className={`rounded-xl border border-red-200 bg-white px-3.5 py-2 font-label text-sm font-semibold text-danger transition-colors hover:bg-red-50 disabled:opacity-50 ${FOCUS}`}
              >
                Disconnect
              </button>
            </div>
            {data.alerts_approved === false && <AlertsNotApprovedNote canTemplates={canTemplates} />}
          </div>
        ) : (
          <div>
            <p className="font-body text-sm text-ink-secondary">
              Connect the WhatsApp you use every day. It takes one message and one tap.
            </p>
            <button type="button" onClick={start} disabled={busy} className="btn-primary mt-4 px-4 py-2 text-sm disabled:opacity-50">
              {busy ? "Getting your code…" : "Connect my WhatsApp"}
            </button>
          </div>
        )}
      </SettingsSection>

      <SettingsSection
        id="owner-whatsapp-examples"
        icon={MessageCircle}
        accent="violet"
        title={onMenus ? "How to use it" : "What you can type"}
        description={onMenus
          ? "Type menu, then tap. Anril shows you what it will do and waits for your Yes."
          : "English, Tamil or Tanglish. Anril shows you what it will do and waits for your Yes."}
      >
        <ul className="space-y-2.5 font-body text-sm">
          {(onMenus ? MENU_STEPS : EXAMPLES).map(([text, does]) => (
            <li key={text}>
              <span className="font-semibold text-ink">“{text}”</span>
              <span className="text-ink-secondary"> {does}</span>
            </li>
          ))}
        </ul>
        <p className="mt-3 font-body text-sm text-ink-secondary">
          <span className="font-semibold text-ink">“customer mode”</span> lets you message your business like a customer, to try
          it out. <span className="font-semibold text-ink">“owner mode”</span> comes back. It also comes back by itself after
          2 hours with no message.
        </p>
        <p className="mt-3 font-body text-xs text-ink-muted">
          Broadcasts, refunds, your team and your plan can only be changed here in Anril. Choose which alerts reach you in Settings › Alerts.
        </p>
      </SettingsSection>

      {connected && (
        <SettingsSection
          id="owner-whatsapp-recent"
          icon={History}
          accent="sky"
          title="Changed from WhatsApp"
          description="The last few things you did from your phone."
        >
          {!data.recent?.length ? (
            <p className="font-body text-sm text-ink-muted">Nothing yet. Type “help” to Anril on WhatsApp to begin.</p>
          ) : (
            <ul className="divide-y divide-border-subtle">
              {data.recent.map((row) => (
                <li key={row.id} className="flex flex-wrap items-baseline gap-x-3 gap-y-1 py-2 font-body text-sm">
                  <span className="w-14 shrink-0 text-xs sm:w-24 text-ink-muted">{relTime(row.created_at)}</span>
                  <span className={`shrink-0 rounded-md px-2 py-0.5 text-[11px] font-semibold ${RECENT_TAG[row.status].className}`}>
                    {RECENT_TAG[row.status].label}
                  </span>
                  <span className="min-w-0 flex-1 whitespace-pre-line break-words text-ink-secondary">{row.result}</span>
                </li>
              ))}
            </ul>
          )}
        </SettingsSection>
      )}

      <ConfirmModal
        open={confirmOff}
        onClose={() => { if (!busy) setConfirmOff(false); }}
        onConfirm={() => disconnect("Disconnected. That phone can no longer use your account.")}
        title="Disconnect this phone"
        description="It stops working at once, and alerts stop going to it. You can connect again any time."
        tone="danger"
        confirmLabel="Disconnect"
        loading={busy}
        loadingLabel="Disconnecting…"
      />
    </div>
  );
}

function Plain({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="rounded-2xl border border-border bg-white p-5">
      <h2 className="flex items-center gap-2 font-display text-base font-bold text-ink">
        <MessageCircle size={16} className="text-primary" aria-hidden="true" />
        {title}
      </h2>
      <p className="mt-1.5 font-body text-sm text-ink-secondary">{children}</p>
    </div>
  );
}
