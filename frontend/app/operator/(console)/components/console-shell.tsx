"use client";
import { Fragment, useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { Clock, Search } from "lucide-react";
import useSWR from "swr";
import { operatorFetch } from "@/lib/operator";
import type { AttentionResponse } from "@/lib/operatorAttention";
import { createClient } from "@/lib/supabase/client";
import { AnrilLogo } from "@/components/logo";
import { ConfirmModal } from "@/components/ConfirmModal";
import { AlertBell } from "./alert-bell";
import { CONSOLE_PAGES, HOME_HREF, OPEN_PALETTE_EVENT, consolePageFor, countLabel } from "./console-nav";

/** Shared with the home page and Needs attention: one fetch, one cache key. */
export function useAttention() {
  return useSWR<AttentionResponse>("operator:attention", () => operatorFetch<AttentionResponse>("/api/v1/operator/attention"), { refreshInterval: 60_000 });
}

/** The Anril four-square mark, as on the logo. */
export function AnrilMark({ size = 26 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 200 200" aria-hidden className="block">
      <rect x="0" y="0" width="95" height="95" rx="26" fill="#0A1528" />
      <rect x="105" y="0" width="95" height="95" rx="26" fill="#038285" />
      <rect x="0" y="105" width="95" height="95" rx="26" fill="#0A1528" />
      <rect x="105" y="105" width="95" height="95" rx="26" fill="#0A1528" />
    </svg>
  );
}

export function SearchPill({ className = "" }: { className?: string }) {
  return (
    <button
      type="button"
      onClick={() => window.dispatchEvent(new Event(OPEN_PALETTE_EVENT))}
      className={`flex h-9 items-center gap-2 rounded-lg border border-border bg-white pl-3 pr-1.5 text-left text-[13px] text-ink-muted transition-colors hover:border-[#cbd5e1] ${className}`}
    >
      <Search size={14} aria-hidden />
      <span className="flex-1 truncate">Search…</span>
      <kbd className="rounded-md border border-border px-1.5 py-0.5 font-mono text-[10.5px] text-ink-secondary">Ctrl K</kbd>
    </button>
  );
}

function HeaderTools({ userEmail }: { userEmail: string }) {
  const router = useRouter();
  const [showSignOut, setShowSignOut] = useState(false);
  const [time, setTime] = useState("");

  useEffect(() => {
    const tick = () => setTime(new Date().toLocaleTimeString("en-US", { hour12: false, hour: "2-digit", minute: "2-digit" }));
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, []);

  async function handleSignOut() {
    const supabase = createClient();
    await supabase.auth.signOut({ scope: "local" });
    router.push("/operator/login");
  }

  return (
    <div className="flex shrink-0 items-center gap-2.5">
      <div className="flex h-[34px] items-center gap-1.5 rounded-lg border border-border px-3 font-mono text-[13px] font-semibold tracking-wide text-ink">
        <Clock size={13} className="opacity-50" />
        <span>{time || "00:00"}</span>
      </div>
      <AlertBell />
      <button
        onClick={() => setShowSignOut(true)}
        className="flex h-9 w-9 items-center justify-center rounded-full bg-primary text-sm font-bold text-white transition-colors hover:bg-primary-dark"
        title={userEmail}
      >
        {(userEmail || "O")[0].toUpperCase()}
      </button>
      <ConfirmModal
        open={showSignOut}
        onClose={() => setShowSignOut(false)}
        onConfirm={handleSignOut}
        title="Sign Out"
        description={`Are you sure you want to sign out of the operator console?\n\n${userEmail}`}
        tone="danger"
        confirmLabel="Sign Out"
      />
    </div>
  );
}

/** Slim strip of page icons on every page but the home; any page is one click away. */
function IconStrip({ activeHref }: { activeHref: string | null }) {
  const { data } = useAttention();
  return (
    <nav aria-label="Admin console" className="fixed inset-y-0 left-0 z-40 flex w-[72px] flex-col items-center gap-1 border-r border-border bg-white px-3">
      <Link href={HOME_HREF} aria-label="Home" className="group relative flex h-16 w-full shrink-0 items-center justify-center">
        <span className="flex h-11 w-11 items-center justify-center rounded-xl transition-colors group-hover:bg-surface-mid"><AnrilMark /></span>
        <Tip label="Home · all cards" />
      </Link>
      {CONSOLE_PAGES.map((p, i) => {
        const active = p.href === activeHref;
        const count = data && p.count ? countLabel(p.count(data.counts)) : null;
        const Icon = p.icon;
        return (
          <Fragment key={p.href}>
            {i > 0 && CONSOLE_PAGES[i - 1].group !== p.group && <span className="my-1.5 h-px w-8 shrink-0 bg-border" />}
            <Link
              href={p.href}
              aria-label={p.label}
              aria-current={active ? "page" : undefined}
              className={`group relative flex h-10 w-11 shrink-0 items-center justify-center rounded-xl transition-colors ${
                active ? "bg-primary-light text-primary" : "text-ink-secondary hover:bg-surface-mid hover:text-ink"
              }`}
            >
              <Icon size={19} strokeWidth={1.9} aria-hidden />
              {count && (
                <span className={`absolute -right-0.5 -top-0.5 flex h-[18px] min-w-[18px] items-center justify-center rounded-full border-2 border-white px-1 text-[9.5px] font-bold ${
                  p.urgent ? "bg-danger text-white" : "bg-primary-muted text-[#04585b]"
                }`}>{count}</span>
              )}
              <Tip label={p.label} />
            </Link>
          </Fragment>
        );
      })}
    </nav>
  );
}

function Tip({ label }: { label: string }) {
  return (
    <span className="pointer-events-none absolute left-[calc(100%+10px)] top-1/2 z-50 -translate-y-1/2 whitespace-nowrap rounded-lg bg-ink px-2.5 py-1.5 text-xs font-semibold text-white opacity-0 shadow-lg transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100">
      {label}
    </span>
  );
}

/** The console's frame. Home: a slim strip with the logo and tools. Every other page: the icon strip on the left
 *  and a header that carries the page's title, so pages don't repeat it. */
export function ConsoleShell({ userEmail, children }: { userEmail: string; children: React.ReactNode }) {
  const pathname = usePathname();
  const page = consolePageFor(pathname);

  if (pathname === HOME_HREF) {
    return (
      <div className="min-h-screen bg-[#f6f8fa] lg:h-screen lg:overflow-hidden">
        <header className="flex h-14 items-center justify-between gap-4 px-7">
          <div className="flex items-center gap-2">
            <AnrilLogo className="h-5 w-auto text-ink" />
            <span className="rounded bg-primary-light px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.15em] text-primary">Admin</span>
          </div>
          <HeaderTools userEmail={userEmail} />
        </header>
        <main>{children}</main>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-background">
      <IconStrip activeHref={page?.href ?? null} />
      <div className="pl-[72px]">
        <header className="sticky top-0 z-30 flex h-16 items-center gap-4 border-b border-border bg-white px-6">
          <div className="min-w-0 flex-1">
            <h1 className="truncate font-display text-[17px] font-bold leading-tight text-ink">{page?.label ?? "Admin console"}</h1>
            {page && !pathname?.startsWith("/operator/client/") && (
              <p className="mt-0.5 truncate text-xs text-ink-muted">{page.subtitle}</p>
            )}
          </div>
          <SearchPill className="hidden w-64 md:flex" />
          <HeaderTools userEmail={userEmail} />
        </header>
        <main className="min-h-[calc(100vh-4rem)]">{children}</main>
      </div>
    </div>
  );
}
