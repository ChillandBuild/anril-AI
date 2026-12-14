"use client";
import { useEffect } from "react";
import { BrainTabs } from "@/components/brain/BrainTabs";
import { SkeletonCard } from "../components/skeleton";
import type { SectionType } from "../nav";
import { AiBehaviourTab } from "./config/ai-behaviour";
import { BusinessRulesTab } from "./config/business-rules";
import { ChannelsTab } from "./config/channels";
import { SetupChecklist } from "./config/checklist";
import { IntegrationsTab } from "./config/integrations";
import { SaveBar } from "./config/save-bar";
import { CONFIG_TABS, type ConfigTab } from "./config/setup";
import { useClientConfig } from "./config/useClientConfig";

const TAB_CONTENT = { channels: ChannelsTab, ai: AiBehaviourTab, rules: BusinessRulesTab, integrations: IntegrationsTab };

export function ConfigView({ tenantId, tab, onTabChange, onOpenSection, onUnsavedChange }: {
  tenantId: string;
  tab: ConfigTab;
  onTabChange: (tab: ConfigTab) => void;
  onOpenSection: (section: SectionType) => void;
  /** Tells the page whether leaving would lose typed text. */
  onUnsavedChange: (unsaved: boolean) => void;
}) {
  const c = useClientConfig(tenantId);
  const { config, error } = c;
  const hasUnsaved = c.unsaved.length > 0;

  useEffect(() => {
    onUnsavedChange(hasUnsaved);
    return () => onUnsavedChange(false);
  }, [hasUnsaved, onUnsavedChange]);

  useEffect(() => {
    if (!hasUnsaved) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [hasUnsaved]);

  if (c.loading) {
    return (
      <div className="space-y-6">
        <div className="grid grid-cols-2 gap-4">
          {Array.from({ length: 4 }).map((_, i) => <SkeletonCard key={i} />)}
        </div>
        <div className="grid grid-cols-3 gap-4">
          {Array.from({ length: 3 }).map((_, i) => <SkeletonCard key={i} />)}
        </div>
      </div>
    );
  }

  if (!config) {
    return error ? (
      <div className="p-4 bg-red-50 border border-danger/20 rounded-xl text-sm text-danger">
        {error}
      </div>
    ) : null;
  }

  return (
    <div className="space-y-5">
      {/* A failed save keeps the page, so typed text is still there to try again. */}
      {error && (
        <div role="alert" className="flex items-center justify-between gap-3 rounded-xl border border-danger/20 bg-red-50 p-3 text-sm text-danger">
          {error}
          <button type="button" onClick={() => c.setError(null)} className="text-xs underline">dismiss</button>
        </div>
      )}
      <SetupChecklist
        rows={c.checklist}
        onOpen={(target) => (target === "knowledge" || target === "team" ? onOpenSection(target) : onTabChange(target))}
      />
      <BrainTabs
        label="Configuration"
        activeId={tab}
        onSelect={(id) => onTabChange(id as ConfigTab)}
        sections={CONFIG_TABS.map(({ id, label }) => {
          const Content = TAB_CONTENT[id];
          return { id, label, description: "", content: <Content c={c} config={config} /> };
        })}
      />
      <SaveBar fields={c.unsaved} saving={c.savingAll} onSave={() => void c.saveAll()} onDiscard={c.discardAll} />
    </div>
  );
}
