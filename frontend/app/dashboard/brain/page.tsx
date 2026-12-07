"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { AlertTriangle, Loader2 } from "lucide-react";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import { announceApprovalsChanged } from "@/components/brain/approvalsEvent";
import { BrainHeader } from "@/components/brain/BrainHeader";
import { brainPageState } from "@/components/brain/brainPageState";
import { BrainSkeleton } from "@/components/brain/BrainSkeleton";
import { BrainStatusLine } from "@/components/brain/BrainStatusLine";
import { BrainTabs } from "@/components/brain/BrainTabs";
import { CouldntAnswerCard } from "@/components/brain/CouldntAnswerCard";
import { HandoverFeed } from "@/components/brain/HandoverFeed";
import { InputsList } from "@/components/brain/InputsList";
import { OverviewTab } from "@/components/brain/OverviewTab";
import { TestAira } from "@/components/brain/TestAira";
import { NEEDS_MANAGE_REASON } from "@/components/brain/testAiraLogic";
import { useBrainData } from "@/components/brain/useBrainData";
import { useBrainOverview } from "@/components/brain/useBrainOverview";
import { WaitingOnYou } from "@/components/brain/WaitingOnYou";

const TEST_AIRA_ENDPOINT = "/api/v1/brain/sandbox";
const SECTION_IDS = ["overview", "approvals", "knowledge", "handovers", "test"];
/** Test Anril fills the screen under the header, status line and tabs; it scrolls inside itself. */
const TEST_CHAT_HEIGHT = "h-[calc(100dvh-18rem)] min-h-[22rem]";

function ErrorState({ message, isRetrying, onRetry }: { message: string; isRetrying: boolean; onRetry: () => void }) {
  return (
    <div role="alert" className="flex flex-col items-start gap-3 rounded-2xl border border-rose-200 bg-rose-50/60 p-4 sm:p-5">
      <div className="flex min-w-0 items-start gap-2.5">
        <AlertTriangle size={16} className="mt-0.5 shrink-0 text-danger" aria-hidden />
        <p className="min-w-0 break-words font-body text-sm text-ink">{message}</p>
      </div>
      <button
        type="button"
        onClick={onRetry}
        disabled={isRetrying}
        className="inline-flex min-h-9 items-center rounded-lg border border-border bg-white px-3 font-label text-xs font-bold text-ink hover:border-primary/40 disabled:opacity-50"
      >
        {isRetrying && <Loader2 size={12} className="mr-1.5 animate-spin" aria-hidden />}
        Try again
      </button>
    </div>
  );
}

export default function AiraBrainPage() {
  const { role, permissions, loading: roleLoading } = useAuthRole();
  const searchParams = useSearchParams();
  const router = useRouter();
  const testQuestion = (searchParams.get("question") ?? "").slice(0, 2000);
  const requestedSection = searchParams.get("section");
  const canView = role === "owner" || permissions.includes("brain.view");
  const canManage = role === "owner" || permissions.includes("knowledge.manage");
  const isOwner = role === "owner";
  const canManageSettings = isOwner || permissions.includes("settings.manage");

  const { data, error, isLoading, isRetrying, panelKey, refreshError, retry } = useBrainData(canView);
  const overview = useBrainOverview(canView);
  const pageState = brainPageState({
    roleLoading,
    canView,
    brainLoading: isLoading,
    brainError: data === null ? error : null,
    overviewLoading: overview.isLoading,
  });

  const [activeSection, setActiveSection] = useState("overview");
  const [pendingAnchor, setPendingAnchor] = useState<string | null>(null);
  const pageRef = useRef<HTMLDivElement>(null);
  const workspaceRef = useRef<HTMLDivElement>(null);
  const landedOn = useRef<string | null>(null);
  const linkedSection = requestedSection && SECTION_IDS.includes(requestedSection) ? requestedSection : null;

  useEffect(() => {
    if (linkedSection) setActiveSection(linkedSection);
  }, [linkedSection]);

  // A link to one section (Test chat on Teach & offers, "All approvals") must land on it. The page now
  // opens fully loaded, but keep the tabs in view for a moment while it settles, until the person
  // scrolls or types.
  const ready = pageState === "ready";
  useEffect(() => {
    const page = pageRef.current;
    const target = workspaceRef.current;
    if (!ready || !linkedSection || !page || !target || landedOn.current === linkedSection) return;
    const land = () => target.scrollIntoView({ block: "start" });
    const observer = new ResizeObserver(land);
    const events = ["wheel", "touchstart", "keydown", "mousedown"] as const;
    const stop = () => {
      observer.disconnect();
      events.forEach((name) => window.removeEventListener(name, done));
    };
    // Marked only when the hold ends, not on cleanup: dev mode runs this effect twice.
    function done() {
      landedOn.current = linkedSection;
      stop();
    }
    land();
    observer.observe(page);
    events.forEach((name) => window.addEventListener(name, done, { passive: true }));
    const timer = window.setTimeout(done, 2000);
    return () => {
      window.clearTimeout(timer);
      stop();
    };
  }, [ready, linkedSection]);

  function addAnswer(question: string) {
    router.push(`/dashboard/knowledge?${new URLSearchParams({ tab: "situations", question })}`);
  }

  function openAnchor(anchor: string) {
    setActiveSection("approvals");
    setPendingAnchor(anchor);
  }

  useEffect(() => {
    function followHash() {
      const anchor = window.location.hash.slice(1);
      if (["brain-conflicts", "brain-failed-files", "brain-templates"].includes(anchor)) openAnchor(anchor);
    }
    followHash();
    window.addEventListener("hashchange", followHash);
    return () => window.removeEventListener("hashchange", followHash);
  }, []);

  useEffect(() => {
    if (!pendingAnchor || !data || pageState !== "ready") return;
    document.getElementById(pendingAnchor)?.scrollIntoView({ block: "nearest" });
    setPendingAnchor(null);
  }, [pendingAnchor, data, pageState]);

  if (pageState === "denied") {
    return (
      <div className="w-full rounded-2xl border border-border bg-white p-5">
        <p className="font-body text-sm text-ink-secondary">You don&apos;t have access to Anril Brain.</p>
      </div>
    );
  }

  if (pageState === "loading") return <BrainSkeleton />;

  if (pageState === "error" || data === null) {
    return <ErrorState message={error ?? "Couldn't load Anril Brain."} isRetrying={isRetrying} onRetry={retry} />;
  }

  return (
    <div ref={pageRef} className="flex w-full min-w-0 flex-col gap-4">
      <BrainHeader
        aiOn={data.status.auto_reply === "on"}
        canSwitch={canManageSettings}
        canUndo={canManage}
        onChanged={() => { retry(); overview.retry(); }}
        onRefresh={() => { retry(); overview.retry(); }}
        refreshing={isRetrying}
      />
      {refreshError && <p role="alert" className="font-body text-sm text-danger">{refreshError} Showing the last loaded status; try refreshing again.</p>}
      <BrainStatusLine brain={data} onSelect={setActiveSection} canManageSettings={canManageSettings} />
      <div ref={workspaceRef} className="min-w-0 scroll-mt-20">
        <BrainTabs
          activeId={activeSection}
          onSelect={setActiveSection}
          sections={[
            {
              id: "overview",
              label: "Overview",
              description: "How Anril is doing and what it knows.",
              content: (
                <OverviewTab
                  overview={overview.overview}
                  report={overview.report}
                  reportPending={overview.reportPending}
                  error={overview.error}
                  retry={overview.retry}
                  setOverview={overview.setOverview}
                  canManage={canManageSettings}
                  canSeeMoney={isOwner || permissions.includes("deals.view")}
                />
              ),
            },
            {
              id: "approvals",
              label: "Needs you",
              description: "Resolve things that disagree and fix files Anril could not read.",
              count: data.waiting.count,
              content: (
                <WaitingOnYou
                  waiting={data.waiting}
                  canManage={canManage}
                  isOwner={isOwner}
                  panelKey={panelKey}
                  onConflictsChanged={announceApprovalsChanged}
                  onTest={() => setActiveSection("test")}
                />
              ),
            },
            {
              id: "knowledge",
              label: "Knowledge",
              description: "Check the information Anril reads before answering.",
              content: (
                <>
                  <InputsList inputs={data.inputs} showTitle={false} />
                  <CouldntAnswerCard canManage={canManage} />
                </>
              ),
            },
            {
              id: "handovers",
              label: "Handovers",
              description: "See which conversations needed a person.",
              content: <HandoverFeed handovers={data.handovers} canManageKnowledge={canManage} showFilters />,
            },
            {
              id: "test",
              scrollable: false,
              label: "Test Anril",
              description: "Try a customer message and inspect Anril’s response.",
              content: (
                <TestAira
                  endpoint={TEST_AIRA_ENDPOINT}
                  canUse={canManage}
                  disabledReason={NEEDS_MANAGE_REASON}
                  initialQuestion={testQuestion}
                  onAddAnswer={canManage ? addAnswer : undefined}
                  heightClass={TEST_CHAT_HEIGHT}
                />
              ),
            },
          ]}
        />
      </div>
    </div>
  );
}
