"use client";
// Admin console home: every area as a live card. Inside a page, the icon strip reaches any other page in one click.
import Link from "next/link";
import useSWR from "swr";
import { ChevronRight, TrendingDown, TrendingUp } from "lucide-react";
import { operatorFetch } from "@/lib/operator";
import type { AttentionCounts } from "@/lib/operatorAttention";
import { CLIENTS_HREF, CONSOLE_PAGES } from "./components/console-nav";
import { SearchPill, useAttention } from "./components/console-shell";
import { fmtCost } from "./ai-spend/format";

type ClientRow = { id: string; name: string; status: string };
type SpendTotals = { estimated_cost: number; trend_pct: number | null };

const page = (href: string) => CONSOLE_PAGES.find((p) => p.href === href)!;
const AVATAR_TINTS = ["bg-primary-muted", "bg-[#e0e7ff]", "bg-[#fef3c7]", "bg-[#fce7f3]"];
const DOT: Record<string, string> = { critical: "bg-danger", warning: "bg-warning", info: "bg-ink-muted", request: "bg-[#3fbcbf]" };

function greeting(now: Date): string {
  const h = now.getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

/** Whole rupees on a card; paise only when the spend is under a rupee, so real spend never shows as ₹0. */
function rupees(n: number): string {
  return n > 0 && n < 1 ? fmtCost(n) : `₹${Math.round(n).toLocaleString("en-IN")}`;
}

function PageIcon({ href, dark }: { href: string; dark?: boolean }) {
  const Icon = page(href).icon;
  return (
    <span className={`flex h-9 w-9 items-center justify-center rounded-[11px] ${dark ? "bg-white/10 text-white" : "bg-primary-light text-primary"}`}>
      <Icon size={18} aria-hidden />
    </span>
  );
}

function TileHead({ href, label, extra, dark }: { href: string; label?: string; extra?: React.ReactNode; dark?: boolean }) {
  return (
    <span className="flex items-center justify-between gap-2">
      <span className="inline-flex items-center gap-2.5 text-[14.5px] font-extrabold">
        <PageIcon href={href} dark={dark} />
        {label ?? page(href).label}
      </span>
      {extra ?? <ChevronRight size={16} className="text-[#94a3b8]" aria-hidden />}
    </span>
  );
}

const TILE = "flex min-h-0 flex-col gap-3 rounded-[20px] border p-5 transition duration-150 hover:-translate-y-0.5 hover:shadow-[0_14px_32px_rgba(10,21,40,0.08)]";
const LIGHT = `${TILE} border-border bg-white text-ink hover:border-[#cbd5e1]`;

export default function OperatorHomePage() {
  const attention = useAttention();
  const clients = useSWR("operator:clients", () => operatorFetch<{ data: ClientRow[] }>("/api/v1/operator/clients"));
  const spend = useSWR("operator:spend-30d", () => operatorFetch<{ data: { totals: SpendTotals } }>("/api/v1/operator/token-usage/fleet?range_days=30"));

  const counts: AttentionCounts | undefined = attention.data?.counts;
  const waiting = counts ? Object.values(counts).reduce((a, b) => a + b, 0) : null;
  const items = attention.data?.items ?? [];
  const list = clients.data?.data ?? [];
  const active = list.filter((c) => c.status === "active").length;
  const totals = spend.data?.data.totals;
  const now = new Date();

  const requests = [
    { label: "Subscription", href: "/operator/subscription-requests", n: counts?.subscription_requests },
    { label: "Password help", href: "/operator/password-help", n: counts?.password_help },
    { label: "SMS credits", href: "/operator/attention#sms-credits", n: counts?.sms_credits },
    { label: "Setup help", href: CLIENTS_HREF, n: counts?.setup_help },
  ];
  const requestTotal = counts ? counts.subscription_requests + counts.password_help + counts.sms_credits + counts.setup_help : null;

  return (
    // On a laptop screen and up the home fits the window exactly: no scrolling, the cards share the height.
    <div className="mx-auto flex w-full max-w-[1240px] flex-col px-8 pb-6 pt-1 lg:h-[calc(100vh-3.5rem)]">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-[11px] font-bold uppercase tracking-[0.1em] text-primary">
            {now.toLocaleDateString("en-IN", { weekday: "long", day: "numeric", month: "long" })}
          </p>
          <h1 className="mt-1 font-display text-[26px] font-extrabold tracking-[-0.02em] text-ink">
            {greeting(now)}
            <span className="ml-3 font-body text-sm font-medium tracking-normal text-ink-muted">
              {waiting === null ? "Checking what needs you…" : waiting === 0 ? "Nothing is waiting on you." : `${waiting} ${waiting === 1 ? "thing needs" : "things need"} you.`}
            </span>
          </h1>
        </div>
        <SearchPill className="w-[340px] max-w-full" />
      </div>

      <div className="mt-5 grid grid-cols-1 gap-4 md:grid-cols-2 lg:min-h-0 lg:flex-1 lg:grid-cols-12 lg:grid-rows-[minmax(0,1fr)_minmax(0,1fr)_auto]">
        {/* Needs attention */}
        <Link href="/operator/attention" className={`${TILE} overflow-hidden border-ink bg-ink text-white md:col-span-2 lg:col-span-5 lg:row-span-2`}>
          <TileHead href="/operator/attention" dark />
          <span className="flex items-baseline gap-2.5">
            <span className="text-[48px] font-extrabold leading-none tracking-[-0.03em]">{waiting ?? "–"}</span>
            <span className="text-sm text-[#aab4c3]">
              waiting on you{counts && counts.alerts_critical > 0 ? ` · ${counts.alerts_critical} urgent` : ""}
            </span>
          </span>
          {attention.error && !attention.data && <span className="text-sm text-[#fda4af]">Couldn&apos;t load. Open the page to retry.</span>}
          {/* As many items as the card's height allows; the rest wait behind "Open all". */}
          <span className="flex min-h-0 flex-1 flex-col gap-2 overflow-hidden">
          {items.slice(0, 3).map((item, i) => (
            <span key={`${item.kind}-${i}`} className="flex items-center gap-3 rounded-xl bg-white/[0.06] px-3.5 py-3">
              <span className={`h-2 w-2 shrink-0 rounded-full ${DOT[item.severity] ?? DOT.info}`} />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[13.5px] font-bold">{item.title}{item.tenant_name ? ` · ${item.tenant_name}` : ""}</span>
                <span className="mt-0.5 block truncate text-xs text-[#aab4c3]">{item.detail}</span>
              </span>
            </span>
          ))}
          {waiting === 0 && <span className="rounded-xl bg-white/[0.06] px-3.5 py-3 text-[13.5px] text-[#cbd5e1]">All clear. New alerts and requests show up here.</span>}
          </span>
          {items.length > 0 && <span className="shrink-0 text-[12.5px] font-bold text-[#78d6d8]">{items.length > 3 ? `+ ${items.length - 3} more · ` : ""}Open all</span>}
        </Link>

        {/* Clients */}
        <Link href={CLIENTS_HREF} className={`${LIGHT} lg:col-span-4`}>
          <TileHead href={CLIENTS_HREF} />
          <span className="flex items-end justify-between gap-3">
            <span>
              <span className="block text-[30px] font-extrabold tracking-[-0.02em]">{clients.data ? list.length : "–"}</span>
              <span className="text-[12.5px] text-ink-muted">
                {clients.error && !clients.data ? "Couldn't load" : clients.data ? `${active} active · ${list.length - active} suspended` : "Loading…"}
              </span>
            </span>
            <span className="flex">
              {list.slice(0, 4).map((c, i) => (
                <span key={c.id} title={c.name} className={`-ml-2 flex h-8 w-8 items-center justify-center rounded-full border-2 border-white text-[10.5px] font-extrabold text-ink first:ml-0 ${AVATAR_TINTS[i]}`}>
                  {c.name.split(/\s+/).map((w) => w[0]).join("").slice(0, 2).toUpperCase()}
                </span>
              ))}
            </span>
          </span>
        </Link>

        {/* Requests: each row opens where it is acted on */}
        <div className="flex min-h-0 flex-col gap-1 overflow-hidden rounded-[20px] border border-border bg-white p-5 lg:col-span-3 lg:row-span-2">
          <span className="mb-1.5 text-ink">
            <TileHead href="/operator/subscription-requests" label="Requests"
              extra={requestTotal ? <span className="rounded-full bg-primary-muted px-2 py-0.5 text-[11px] font-bold text-[#04585b]">{requestTotal}</span> : <span />} />
          </span>
          {requests.map((r) => (
            <Link key={r.label} href={r.href} className="flex items-center gap-3 rounded-xl px-2.5 py-2.5 text-[13.5px] font-semibold text-ink transition-colors hover:bg-surface-mid">
              <span className="flex-1">{r.label}</span>
              {r.n === undefined ? <span className="text-xs text-[#94a3b8]">–</span>
                : r.n === 0 ? <span className="text-xs text-[#94a3b8]">none</span>
                : <span className="rounded-full bg-primary-muted px-2 py-0.5 text-[11px] font-bold text-[#04585b]">{r.n}</span>}
            </Link>
          ))}
        </div>

        {/* AI Spend */}
        <Link href="/operator/ai-spend" className={`${LIGHT} lg:col-span-4`}>
          <TileHead href="/operator/ai-spend" />
          <span className="flex items-end justify-between gap-4">
            <span>
              <span className="block text-[26px] font-extrabold tracking-[-0.02em]">{totals ? rupees(totals.estimated_cost) : "–"}</span>
              <span className="text-[12.5px] text-ink-muted">{spend.error && !spend.data ? "Couldn't load" : "last 30 days, all clients"}</span>
            </span>
            {totals && totals.trend_pct !== null && (
              <span className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-bold ${totals.trend_pct > 0 ? "bg-danger/10 text-danger" : "bg-success/10 text-success"}`}>
                {totals.trend_pct > 0 ? <TrendingUp size={13} aria-hidden /> : <TrendingDown size={13} aria-hidden />}
                {Math.abs(totals.trend_pct)}% vs the 30 days before
              </span>
            )}
          </span>
        </Link>

        {/* The rest */}
        {(["/operator/subscription", "/operator/prompt-template", "/operator/audit-log", "/operator/mcp"] as const).map((href) => (
          <Link key={href} href={href} className={`${LIGHT} gap-2 !p-4 lg:col-span-3`}>
            <TileHead href={href} />
            <span className="line-clamp-2 text-[12.5px] leading-normal text-ink-muted">{page(href).subtitle}</span>
          </Link>
        ))}
      </div>
    </div>
  );
}
