"use client";

import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { cn } from "@/lib/utils";
import { nextTabIndex, type TabKey } from "./brainTabNav";
import type { BrainSection } from "./BrainWorkspace";

/**
 * The Brain page's top tabs. Same sections and ids as the old left nav (deep links keep working);
 * panels stay mounted once visited so a half-typed test chat survives switching tabs. The page scrolls,
 * not each panel.
 */
export function BrainTabs({ sections, activeId, onSelect, actions, label = "Anril Brain sections" }: {
  sections: BrainSection[];
  activeId: string;
  onSelect: (id: string) => void;
  /** Page controls shown on the tabs row from xl up (above the tabs on narrower screens). */
  actions?: ReactNode;
  /** Names the tab row for screen readers. */
  label?: string;
}) {
  const instanceId = useId();
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const [visited, setVisited] = useState<Set<string>>(() => new Set([activeId]));
  const activeIndex = Math.max(0, sections.findIndex((s) => s.id === activeId));
  const active = sections[activeIndex];

  useEffect(() => {
    setVisited((prev) => (prev.has(activeId) ? prev : new Set([...Array.from(prev), activeId])));
  }, [activeId]);

  function onKeyDown(e: React.KeyboardEvent, index: number) {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
    e.preventDefault();
    const next = nextTabIndex(index, e.key as TabKey, sections.length);
    onSelect(sections[next].id);
    tabRefs.current[next]?.focus();
  }

  return (
    <div className="min-w-0">
      <div className="flex flex-col gap-2 xl:flex-row xl:items-stretch xl:gap-0">
      {actions && (
        <div className="flex shrink-0 items-center justify-end xl:order-last xl:border-b xl:border-border-subtle xl:pl-4">{actions}</div>
      )}
      <div role="tablist" aria-label={label} className="flex min-w-0 flex-1 flex-nowrap gap-1 overflow-x-auto border-b border-border-subtle [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
        {sections.map((section, index) => {
          const selected = section.id === active.id;
          return (
            <button
              key={section.id}
              ref={(el) => { tabRefs.current[index] = el; }}
              type="button"
              role="tab"
              id={`${instanceId}-tab-${section.id}`}
              aria-selected={selected}
              aria-controls={`${instanceId}-${section.id}`}
              tabIndex={selected ? 0 : -1}
              onClick={() => onSelect(section.id)}
              onKeyDown={(e) => onKeyDown(e, index)}
              className={cn(
                "-mb-px flex min-h-11 shrink-0 items-center gap-2 whitespace-nowrap border-b-2 px-3 font-label text-sm font-bold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary",
                selected ? "border-primary text-ink" : "border-transparent text-ink-secondary hover:text-ink",
              )}
            >
              {section.label}
              {section.count !== undefined && section.count > 0 && (
                <span className="rounded-full bg-amber-50 px-2 py-0.5 text-xs font-semibold text-warning">{section.count}</span>
              )}
            </button>
          );
        })}
      </div>
      </div>
      <div className="pt-4">
        {sections.map((section) => (
          <div
            key={section.id}
            id={`${instanceId}-${section.id}`}
            role="tabpanel"
            aria-labelledby={`${instanceId}-tab-${section.id}`}
            hidden={section.id !== active.id}
            className="min-w-0"
          >
            {(visited.has(section.id) || section.id === active.id) && <div className="flex min-w-0 flex-col gap-4 pb-2">{section.content}</div>}
          </div>
        ))}
      </div>
    </div>
  );
}
