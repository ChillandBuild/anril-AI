// The client page's menu: which pages exist, how they are grouped, and which addresses (?section=) open.
import {
  LayoutDashboard, MessageSquare, Users, RadioTower, Upload,
  FileCheck, Layers, BookOpen, BarChart2, Phone, Calendar, StickyNote,
  Wrench, Activity, Settings, Settings2, Database, FileText, Trash2, Cpu,
  ShieldCheck, Brain, Lock, LayoutGrid, PowerOff, SlidersHorizontal,
} from "lucide-react";

export type SectionType =
  | "overview" | "conversations" | "segments"
  | "inbound" | "outbound" | "templates" | "numbers"
  | "knowledge" | "analytics" | "team" | "roles"
  | "tc-upload" | "tc-dialer" | "tc-scheduled" | "tc-notes"
  | "modules" | "brain" | "config" | "ai-policy" | "entitlements" | "private-send" | "token-usage" | "health" | "management" | "data-ops" | "audit-logs" | "suspend" | "delete-client";

export type NavItem = {
  key: SectionType;
  icon: typeof LayoutDashboard;
  label: string;
  toggleKey?: string;
  dependsOn?: "outbound" | "messaging" | "any";
};

export const PRODUCT_NAV: NavItem[] = [
  { key: "overview", icon: LayoutDashboard, label: "Dashboard" },
  { key: "conversations", icon: MessageSquare, label: "Conversations", dependsOn: "messaging" },
  { key: "segments", icon: Users, label: "Segments", dependsOn: "messaging" },
  { key: "inbound", icon: RadioTower, label: "Inbound Leads", toggleKey: "inbound_leads" },
  { key: "outbound", icon: Upload, label: "Outbound Leads", toggleKey: "outbound_leads" },
  { key: "templates", icon: FileCheck, label: "Templates", dependsOn: "outbound" },
  { key: "numbers", icon: Layers, label: "Numbers Pool", dependsOn: "messaging" },
  { key: "knowledge", icon: BookOpen, label: "Knowledge Base", dependsOn: "messaging" },
  { key: "analytics", icon: BarChart2, label: "Analytics", dependsOn: "messaging" },
  // Managing staff is meaningless with nothing active to staff -- Team/Roles
  // auto-follow whether ANY product feature (messaging or telecalling) is on,
  // same as everything else here, rather than getting their own independent
  // toggle that wouldn't map to any purchasable feature_catalog row.
  { key: "team", icon: Users, label: "Team", dependsOn: "any" },
  { key: "roles", icon: ShieldCheck, label: "Roles", dependsOn: "any" },
];

export const TC_SUB_NAV: { key: SectionType; icon: typeof Phone; label: string; featureKey: string }[] = [
  { key: "tc-upload", icon: Upload, label: "Upload", featureKey: "telecalling.upload" },
  { key: "tc-dialer", icon: Phone, label: "Dialer", featureKey: "telecalling.dialer" },
  { key: "tc-scheduled", icon: Calendar, label: "Scheduled Calls", featureKey: "telecalling.scheduled" },
  { key: "tc-notes", icon: StickyNote, label: "Call Notes", featureKey: "telecalling.notes" },
];

export interface NavGroup {
  label: string;
  items: NavItem[];
  /** Closed until clicked, or until one of its pages is the one showing. */
  collapsed?: boolean;
  tone?: "danger";
}

export const OPERATOR_NAV_GROUPS: NavGroup[] = [
  {
    label: "Overview",
    items: [
      { key: "modules", icon: LayoutGrid, label: "Modules" },
      { key: "health", icon: Activity, label: "Health" },
    ],
  },
  {
    label: "Setup",
    items: [
      { key: "config", icon: Wrench, label: "Configuration" },
      { key: "ai-policy", icon: SlidersHorizontal, label: "AI & Memory Policy" },
      { key: "brain", icon: Brain, label: "Anril Brain" },
      { key: "private-send", icon: Lock, label: "Private Send" },
    ],
  },
  {
    label: "Plan and usage",
    items: [
      { key: "entitlements", icon: Settings2, label: "Entitlements & Usage" },
      { key: "token-usage", icon: Cpu, label: "Token Consumption" },
    ],
  },
  {
    label: "Records",
    items: [
      { key: "audit-logs", icon: FileText, label: "Audit Logs" },
      { key: "management", icon: Settings, label: "Management" },
    ],
  },
  {
    label: "Danger zone",
    collapsed: true,
    tone: "danger",
    items: [
      { key: "data-ops", icon: Database, label: "Data Ops" },
      { key: "suspend", icon: PowerOff, label: "Suspend" },
      { key: "delete-client", icon: Trash2, label: "Delete Client" },
    ],
  },
];

export const VALID_SECTIONS: SectionType[] = [
  ...PRODUCT_NAV.map((i) => i.key),
  ...TC_SUB_NAV.map((i) => i.key),
  ...OPERATOR_NAV_GROUPS.flatMap((g) => g.items.map((i) => i.key)),
];

// Release B's AI & Memory Policy screen stays hidden unless this build switches it on (off in production).
// The backend answers 404 for its API too while ANRIL_RELEASE_B_POLICY_UI_ENABLED is off.
export function policyScreenEnabled(flag = process.env.NEXT_PUBLIC_RELEASE_B_POLICY_UI_ENABLED): boolean {
  return flag === "1" || flag === "true";
}

export function visibleOperatorNavGroups(enabled = policyScreenEnabled()): NavGroup[] {
  if (enabled) return OPERATOR_NAV_GROUPS;
  return OPERATOR_NAV_GROUPS.map((g) => ({ ...g, items: g.items.filter((i) => i.key !== "ai-policy") }));
}

export function sectionFromUrl(value: string | null, policyEnabled = policyScreenEnabled()): SectionType {
  if (value === "ai-policy" && !policyEnabled) return "overview";
  return VALID_SECTIONS.find((s) => s === value) ?? "overview";
}

export function groupStartsOpen(group: NavGroup, active: SectionType): boolean {
  return !group.collapsed || group.items.some((i) => i.key === active);
}
