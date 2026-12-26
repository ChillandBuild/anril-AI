"use client";
import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { Activity, Bot, BrainCircuit, Bug, CalendarClock, LogOut, ScrollText, SlidersHorizontal, type LucideIcon } from "lucide-react";
import { ConfirmModal } from "@/components/ConfirmModal";
import { AnrilLogo } from "@/components/logo";
import { createClient } from "@/lib/supabase/client";
import { DEVELOPER_NAV, type DeveloperSlug } from "../nav";

const ICONS: Record<DeveloperSlug, LucideIcon> = {
  bugs: Bug,
  agents: Bot,
  "agent-rules": SlidersHorizontal,
  schedulers: CalendarClock,
  health: Activity,
  logs: ScrollText,
};

/** A column on a laptop; on a phone, a bar on top whose links scroll sideways. */
export function DeveloperSidebar({ userEmail, memoryLab = false, offline = false }: {
  userEmail: string;
  /** Memory Lab is switched on for this server (MEMORY_LAB). */
  memoryLab?: boolean;
  /** Isolated local mode: nobody is signed in, so only Memory Lab opens and there is no Sign out. */
  offline?: boolean;
}) {
  const pathname = usePathname();
  const router = useRouter();
  const [confirmSignOut, setConfirmSignOut] = useState(false);
  const currentLink = useRef<HTMLAnchorElement>(null);

  // On a phone the links scroll sideways: bring the current one into view.
  useEffect(() => {
    currentLink.current?.scrollIntoView({ block: "nearest", inline: "center" });
  }, [pathname]);

  const links = [
    ...(offline ? [] : DEVELOPER_NAV.map(({ slug, label }) => ({ href: `/developer/${slug}`, label, Icon: ICONS[slug] }))),
    ...(memoryLab ? [{ href: "/developer/memory-lab", label: "Memory Lab", Icon: BrainCircuit }] : []),
  ];

  async function signOut() {
    await createClient().auth.signOut({ scope: "local" });
    router.push("/developer/login");
  }

  return (
    <aside className="sticky top-0 z-40 flex flex-col border-b border-border bg-white lg:h-screen lg:w-60 lg:shrink-0 lg:border-b-0 lg:border-r">
      <div className="flex items-center gap-2 px-5 pb-2 pt-4 lg:pb-4 lg:pt-5">
        <AnrilLogo className="h-5 w-auto text-ink" />
        <span className="rounded bg-primary-light px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.15em] text-primary">
          Developer
        </span>
      </div>

      <nav aria-label="Developer console" className="flex gap-1 overflow-x-auto px-3 pb-3 lg:flex-1 lg:flex-col lg:overflow-y-auto">
        {links.map(({ href, label, Icon }) => {
          const active = pathname === href || (pathname?.startsWith(`${href}/`) ?? false);
          return (
            <Link
              key={href}
              ref={active ? currentLink : undefined}
              href={href}
              aria-current={active ? "page" : undefined}
              className={`flex shrink-0 items-center gap-2.5 whitespace-nowrap rounded-xl px-3 py-2 text-sm font-medium transition-colors ${
                active ? "bg-primary-light text-primary" : "text-ink-secondary hover:bg-surface-mid hover:text-ink"
              }`}
            >
              <Icon size={16} aria-hidden />
              {label}
            </Link>
          );
        })}
      </nav>

      <div className="absolute right-3 top-3 lg:static lg:border-t lg:border-border lg:p-3">
        {!offline && (
          <button
            type="button"
            onClick={() => setConfirmSignOut(true)}
            className="flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-sm font-medium text-ink-secondary transition-colors hover:bg-surface-mid hover:text-ink"
          >
            <LogOut size={16} aria-hidden />
            Sign out
          </button>
        )}
        <p className="hidden truncate px-3 pt-1 text-xs text-ink-muted lg:block" title={userEmail}>{userEmail}</p>
      </div>

      <ConfirmModal
        open={confirmSignOut}
        onClose={() => setConfirmSignOut(false)}
        onConfirm={signOut}
        title="Sign out"
        description={`Sign out of the developer console?\n\n${userEmail}`}
        confirmLabel="Sign out"
        tone="danger"
      />
    </aside>
  );
}
