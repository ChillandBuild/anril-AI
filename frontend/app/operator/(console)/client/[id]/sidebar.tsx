"use client";
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Phone, ChevronDown, ChevronRight, ArrowLeft, Power } from "lucide-react";
import { OperatorToggle } from "../../components/operator-toggle";
import {
  OPERATOR_NAV_GROUPS, PRODUCT_NAV, TC_SUB_NAV, groupStartsOpen,
  type NavGroup, type NavItem, type SectionType,
} from "./nav";

export type { SectionType } from "./nav";

interface SidebarProps {
  activeSection: SectionType;
  onSectionChange: (s: SectionType) => void;
  enabledFeatures: string[];
  onToggleFeature: (feature: string) => void;
  featureUpdating: boolean;
  tenantName: string;
  /** "suspended" turns the Suspend entry into Activate. */
  tenantStatus?: string;
}

function OperatorGroup({ group, activeSection, children }: {
  group: NavGroup; activeSection: SectionType; children: React.ReactNode;
}) {
  const [open, setOpen] = useState(() => groupStartsOpen(group, activeSection));
  // A link or button elsewhere on the page can open one of these pages: show where it lives.
  useEffect(() => {
    if (group.items.some((i) => i.key === activeSection)) setOpen(true);
  }, [activeSection, group]);

  const danger = group.tone === "danger";
  const label = `text-[10px] font-semibold uppercase tracking-widest ${danger ? "text-danger" : "text-ink-muted"}`;
  return (
    <div className="pt-3 mt-3 border-t border-[#e2e8f0]">
      {group.collapsed ? (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className={`flex w-full items-center justify-between rounded-lg px-3 py-1 ${label} ${danger ? "hover:bg-danger/5" : "hover:bg-[#f1f5f9]"}`}
        >
          {group.label}
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </button>
      ) : (
        <p className={`px-3 py-1 ${label}`}>{group.label}</p>
      )}
      {open && <div className="space-y-0.5">{children}</div>}
    </div>
  );
}

export function ClientDetailSidebar({
  activeSection, onSectionChange, enabledFeatures, onToggleFeature, featureUpdating, tenantName, tenantStatus
}: SidebarProps) {
  const [tcExpanded, setTcExpanded] = useState(true);
  const router = useRouter();

  const isEnabled = (key: string) => enabledFeatures.includes(key);
  const outboundOn = isEnabled("outbound_leads");
  const inboundOn = isEnabled("inbound_leads");
  const messagingOn = outboundOn || inboundOn;
  const telecallingOn = isEnabled("telecalling");

  function isItemEnabled(item: NavItem): boolean {
    if (item.toggleKey) return isEnabled(item.toggleKey);
    if (item.dependsOn === "outbound") return outboundOn;
    if (item.dependsOn === "messaging") return messagingOn;
    if (item.dependsOn === "any") return messagingOn || telecallingOn;
    return true;
  }

  function FeatureToggle({ featureKey, disabled }: { featureKey: string; disabled?: boolean }) {
    const on = isEnabled(featureKey);
    return (
      <span onClick={(e) => e.stopPropagation()} className="flex-shrink-0">
        <OperatorToggle
          checked={on}
          onChange={() => onToggleFeature(featureKey)}
          disabled={disabled}
          loading={featureUpdating}
          size="sm"
          aria-label={`${on ? "Disable" : "Enable"} ${featureKey.replace(/[._]/g, " ")}`}
        />
      </span>
    );
  }

  function NavItemRow({ item }: { item: NavItem }) {
    const active = activeSection === item.key;
    const enabled = isItemEnabled(item);

    return (
      <div
        onClick={() => onSectionChange(item.key)}
        className={`flex items-center justify-between px-3 py-2 rounded-xl cursor-pointer transition-all duration-150 group ${
          active ? "bg-[var(--primary-50)] text-[var(--primary-800)]" : !enabled ? "opacity-40" : "text-[#0A1528] hover:bg-[#f1f5f9]"
        }`}
      >
        <div className="flex items-center gap-3 min-w-0">
          <item.icon size={16} className={`flex-shrink-0 ${active ? "text-[var(--primary-800)]" : ""}`} />
          <span className={`text-sm font-semibold truncate ${!enabled && !active ? "line-through" : ""}`}>{item.label}</span>
        </div>
        {item.toggleKey && <FeatureToggle featureKey={item.toggleKey} />}
      </div>
    );
  }

  // Only the master "Telecalling" switch and the independent "Upload" switch
  // are interactive — Dialer/Scheduled/Notes are bundled with the master
  // switch server-side (cascade in PATCH /clients/{id}/features), so they're
  // shown as plain status rows rather than their own controls.
  function TcSubRow({ item, indent, interactive }: { item: typeof TC_SUB_NAV[0]; indent?: boolean; interactive: boolean }) {
    const active = activeSection === item.key;
    const enabled = isEnabled(item.featureKey);

    return (
      <div
        onClick={() => onSectionChange(item.key)}
        className={`flex items-center justify-between px-3 py-2 rounded-xl cursor-pointer transition-all duration-150 group ${
          indent ? "ml-4" : ""
        } ${active ? "bg-[var(--primary-50)] text-[var(--primary-800)]" : !enabled ? "opacity-40" : "text-[#0A1528] hover:bg-[#f1f5f9]"}`}
      >
        <div className="flex items-center gap-3 min-w-0">
          <item.icon size={16} className={`flex-shrink-0 ${active ? "text-[var(--primary-800)]" : ""}`} />
          <span className={`text-sm font-semibold truncate ${!enabled && !active ? "line-through" : ""}`}>{item.label}</span>
        </div>
        {interactive && <FeatureToggle featureKey={item.featureKey} />}
      </div>
    );
  }

  return (
    <aside
      className="fixed left-0 h-[calc(100vh-4rem)] w-[240px] bg-background border-r border-[#e2e8f0] flex flex-col z-30 select-none"
      style={{ top: "64px", height: "calc(100vh - 64px)" }}
    >
      <div className="px-4 py-4 border-b border-[#e2e8f0]">
        <button
          onClick={() => router.push("/operator")}
          className="flex items-center gap-1.5 text-xs text-ink-secondary hover:text-ink transition-colors mb-2"
        >
          <ArrowLeft size={12} /> Back to Clients
        </button>
        <p className="text-sm font-bold text-ink truncate">{tenantName}</p>
      </div>

      <div className="flex-grow overflow-y-auto px-3 py-3 space-y-0.5 scrollbar-thin">
        {PRODUCT_NAV.map(item => (
          <NavItemRow key={item.key} item={item} />
        ))}

        {/* Telecalling group */}
        <div>
          <div
            onClick={() => setTcExpanded(!tcExpanded)}
            className={`flex items-center justify-between px-3 py-2 rounded-xl cursor-pointer transition-all duration-150 ${
              ["tc-upload", "tc-dialer", "tc-scheduled", "tc-notes"].includes(activeSection)
                ? "bg-[var(--primary-50)] text-[var(--primary-800)]" : isEnabled("telecalling") ? "text-[#0A1528] hover:bg-[#f1f5f9]" : "text-[#0A1528] opacity-40"
            }`}
          >
            <div className="flex items-center gap-3 min-w-0">
              <Phone size={16} className="flex-shrink-0" />
              <span className="text-sm font-semibold truncate">Telecalling</span>
            </div>
            <div className="flex items-center gap-2">
              <FeatureToggle featureKey="telecalling" />
              {tcExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
            </div>
          </div>
          {tcExpanded && (
            <div className="mt-0.5 space-y-0.5">
              {TC_SUB_NAV.map(item => (
                <TcSubRow key={item.key} item={item} indent interactive={item.key === "tc-upload"} />
              ))}
            </div>
          )}
        </div>

        {OPERATOR_NAV_GROUPS.map((group) => (
          <OperatorGroup key={group.label} group={group} activeSection={activeSection}>
            {group.items.map((item) => (
              <NavItemRow
                key={item.key}
                item={item.key === "suspend" && tenantStatus === "suspended" ? { ...item, icon: Power, label: "Activate" } : item}
              />
            ))}
          </OperatorGroup>
        ))}
      </div>
    </aside>
  );
}
