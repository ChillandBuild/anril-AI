"use client";
import { useState, useEffect, useMemo, Suspense } from "react";
import { usePathname, useRouter } from "next/navigation";
import { FeedbackLockGate } from "./FeedbackLockGate";
import { Sidebar } from "@/components/sidebar";
import { useProductAttribute, useRememberProductPage } from "@/components/nav/products";
import { AgentsSidebar } from "@/components/agents/AgentsSidebar";
import { AuthRoleProvider } from "./contexts/AuthRoleContext";
import { ActiveCallProvider } from "./contexts/ActiveCallContext";
import { SubscriptionProvider } from "./contexts/SubscriptionContext";
import { CalendarPanel } from "@/components/CalendarPanel";
import { SessionTracker } from "@/components/SessionTracker";
import { AppHeader } from "@/components/AppHeader";
import { ClaimBanner } from "@/components/ClaimBanner";
import { ActingBanner } from "@/components/ActingBanner";
import { WhatsAppDisconnectedBanner } from "@/components/WhatsAppDisconnectedBanner";
import { WaitingLeadsPrompt } from "@/components/WaitingLeadsPrompt";
import { MobileDashboardNav } from "@/components/MobileDashboardNav";
import { API_URL, getAuthHeaders } from "@/lib/api";
import { useAuthRole } from "./contexts/AuthRoleContext";
import { AiraLoader } from "@/components/AiraLoader";
import { NotificationProvider } from "@/hooks/useNotifications";
import ChangePasswordCard from "./settings/ChangePasswordCard";

const PING_INTERVAL_MS = 8 * 60 * 1000; // 8 min — keeps Render warm (sleeps after 15 min)

function DashboardAuthGuard({ children }: { children: React.ReactNode }) {
  const { loading: roleLoading, forcePasswordReset, bootstrapError } = useAuthRole();

  if (roleLoading) {
    return <AiraLoader showRetryAfterMs={15000} onRetry={() => window.location.reload()} />;
  }

  if (bootstrapError) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background p-6">
        <div className="w-full max-w-md rounded-2xl border border-red-100 bg-white p-6 text-center shadow-sm">
          <p className="font-label text-[10px] font-black uppercase tracking-wider text-red-600">Workspace access failed</p>
          <p className="mt-3 font-body text-sm leading-6 text-ink-muted">{bootstrapError}</p>
          <button type="button" onClick={() => window.location.reload()} className="btn-primary mt-5 justify-center">
            Retry
          </button>
        </div>
      </div>
    );
  }

  if (forcePasswordReset) {
    return (
      <div className="mx-auto w-full max-w-4xl p-4 md:p-8">
        <div className="mb-4 rounded-3xl border border-amber-200 bg-amber-50 px-5 py-4">
          <p className="font-label text-[10px] font-black uppercase tracking-wider text-amber-700">Password reset required</p>
          <p className="mt-1 font-body text-sm text-ink">Update your temporary password before using the dashboard.</p>
        </div>
        <ChangePasswordCard defaultOpen />
      </div>
    );
  }

  return (
    <>
      <FeedbackLockGate />
      {children}
    </>
  );
}

export function ClientLayout({ children }: { children: React.ReactNode }) {
  const [isCalendarOpen, setIsCalendarOpen] = useState(false);
  const [subStatus, setSubStatus] = useState<"loading" | "none" | "pending_approval" | "active">("loading");
  const [purchasedFeatures, setPurchasedFeatures] = useState<string[]>([]);
  const pathname = usePathname();
  const isMetaAds = pathname?.startsWith("/dashboard/meta-ads") ?? false;
  // Call Review fills the whole pane (its filter bar and KPIs lock to the top); NotesGate pads the telecaller view itself.
  const isCallReviewPage = pathname === "/dashboard/call-reviews";
  // The conversations route renders its own thin inbox rail (Bulkwise-style) and
  // fills the viewport, so we suppress the labeled sidebar + app header there.
  const isInbox = pathname?.startsWith("/dashboard/conversations") ?? false;
  // Anril Agents pages swap Anril's menu for the Agents menu (the Sales | Agents switch at the top of each sidebar moves between them).
  const isAgents = pathname === "/dashboard/agents" || (pathname?.startsWith("/dashboard/agents/") ?? false);
  useRememberProductPage(pathname);
  useProductAttribute(pathname);

  useEffect(() => {
    const ping = () => fetch(`${API_URL}/health`, { method: "GET" }).catch(() => {});
    ping(); // immediate ping on mount to wake server if sleeping
    const id = setInterval(ping, PING_INTERVAL_MS);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    (async () => {
      try {
        const auth = await getAuthHeaders();
        const res = await fetch(`${API_URL}/api/v1/subscriptions/me`, { headers: auth });
        if (res.ok) {
          const data = await res.json();
          setPurchasedFeatures((data.items ?? []).map((item: { feature_key: string }) => item.feature_key));
          setSubStatus(data.status);
        } else {
          setSubStatus("active"); // fail open — e.g. pre-existing/backfilled tenants if the call errors
        }
      } catch {
        setSubStatus("active");
      }
    })();
  }, []);


  const router = useRouter();

  useEffect(() => {
    if (subStatus === "none" || subStatus === "pending_approval") {
      const allowed = pathname === "/dashboard" || pathname === "/dashboard/subscription";
      if (!allowed) {
        router.replace("/dashboard");
      }
    }
  }, [subStatus, pathname, router]);

  const subscription = useMemo(
    () => ({ status: subStatus === "loading" ? "active" as const : subStatus, purchasedFeatures }),
    [subStatus, purchasedFeatures],
  );

  if (subStatus === "loading") {
    return <AiraLoader />;
  }

  // Both layouts nest the sidebar in the same place (a div, with CalendarPanel
  // after it), so React keeps one sidebar when moving to and from Chats: its
  // scroll position stays and an open section closes smoothly.
  if (isInbox) {
    return (
      <SubscriptionProvider value={subscription}>
        <AuthRoleProvider>
          <ActiveCallProvider>
            <NotificationProvider>
              <SessionTracker />
              <DashboardAuthGuard>
                <div className="relative h-[100dvh] overflow-hidden bg-background">
                  {/* Collapsed Dashboard Rail (md+) */}
                  <div className="hidden lg:block">
                    <Sidebar />
                  </div>
                  {children}
                  <MobileDashboardNav />
                </div>
                <CalendarPanel isOpen={isCalendarOpen} onClose={() => setIsCalendarOpen(false)} />
              </DashboardAuthGuard>
            </NotificationProvider>
          </ActiveCallProvider>
        </AuthRoleProvider>
      </SubscriptionProvider>
    );
  }

  return (
    <SubscriptionProvider value={subscription}>
      <AuthRoleProvider>
        <ActiveCallProvider>
          <NotificationProvider>
            <SessionTracker />
            <DashboardAuthGuard>
              <div className="flex min-h-[100dvh] overflow-x-clip bg-background">
                <div className="hidden lg:block">
                  {isAgents ? <AgentsSidebar /> : <Sidebar />}
                </div>

                <main className="flex min-h-[100dvh] min-w-0 flex-1 flex-col pt-14 lg:ml-[var(--shell-left)] md:pt-16">
                  <Suspense fallback={<div className="fixed inset-x-0 top-0 z-40 h-14 border-b border-[#e2e8f0] bg-background lg:left-[var(--shell-left)] md:h-16" />}>
                    <AppHeader onOpenCalendar={() => setIsCalendarOpen(true)} />
                  </Suspense>
                  <ActingBanner />
                  <ClaimBanner />
                  <WhatsAppDisconnectedBanner />
                  <WaitingLeadsPrompt />
                  <div className={isCallReviewPage
                    ? "w-full min-w-0 max-w-none"
                    : isMetaAds
                    ? "w-full min-w-0 max-w-none overflow-x-clip px-3 py-4 pb-[calc(var(--mobile-nav-h)+env(safe-area-inset-bottom)+1.5rem)] sm:px-4 lg:pb-28 md:px-5 md:pt-5"
                    // Every page uses the Customers spacing: 20px under the header, 28px at the sides.
                    // md:pt-5, not md:py-5: the phone bar shows until lg, so the bottom padding has to clear it until lg:pb-28.
                    : "w-full min-w-0 max-w-none overflow-x-clip px-3 py-4 pb-[calc(var(--mobile-nav-h)+env(safe-area-inset-bottom)+1.5rem)] sm:px-4 lg:pb-28 md:px-7 md:pt-5"}>
                    {children}
                  </div>
                </main>

                {!isAgents && <MobileDashboardNav />}
              </div>
              <CalendarPanel isOpen={isCalendarOpen} onClose={() => setIsCalendarOpen(false)} />
            </DashboardAuthGuard>
          </NotificationProvider>
        </ActiveCallProvider>
      </AuthRoleProvider>
    </SubscriptionProvider>
  );
}
