// The admin side of the client dashboard menu. Every client menu page (components/nav/navSections.ts)
// must belong to exactly one module here, and every module needs a status row in
// backend/app/services/operator_modules.py (same keys). lib/operatorModules.test.ts fails the build
// when a client page is added without an entry, so the operator console cannot fall behind again.

export type ModulePriority = "high" | "medium" | "low";

export interface AdminModule {
  key: string;
  label: string;
  priority: ModulePriority;
  /** Client menu page keys (navSections.ts) that this module covers. */
  navKeys: readonly string[];
}

export const ADMIN_MODULES: readonly AdminModule[] = [
  { key: "sms", label: "SMS (DLT, send, reports)", priority: "high", navKeys: ["sms", "sms-setup", "sms-send", "sms-contacts", "sms-reports", "sms-transactions", "sms-developer"] },
  { key: "otp", label: "OTP", priority: "high", navKeys: ["otp-overview", "otp", "otp-history", "otp-settings"] },
  { key: "meta-ads", label: "Meta Ads", priority: "high", navKeys: ["meta-ads"] },
  { key: "google-ads", label: "Google Ads", priority: "high", navKeys: ["google-ads"] },
  { key: "auto-messages", label: "Auto-Messages and follow-ups", priority: "high", navKeys: ["auto-messages"] },
  { key: "journeys", label: "Journeys", priority: "high", navKeys: ["journeys"] },
  { key: "orders", label: "Orders and payments", priority: "high", navKeys: ["deals"] },
  { key: "calling", label: "Calling and bulk calls", priority: "medium", navKeys: ["calling", "leads-to-call", "bulk-calls", "bulk-calls-interested"] },
  { key: "call-reviews", label: "Call reviews and Call IQ", priority: "medium", navKeys: ["call-reviews", "call-iq-live", "call-iq-evaluation", "call-iq-results"] },
  { key: "bookings", label: "Bookings", priority: "medium", navKeys: ["bookings"] },
  { key: "expenses", label: "Expenses", priority: "medium", navKeys: ["expenses"] },
  { key: "purchases", label: "Purchases and suppliers", priority: "medium", navKeys: ["purchases"] },
  { key: "catalogue", label: "Catalogue and stock", priority: "medium", navKeys: ["catalogue"] },
  { key: "conversations", label: "Chats", priority: "medium", navKeys: ["conversations"] },
  { key: "customers", label: "Customers", priority: "medium", navKeys: ["segments"] },
  { key: "inbound-leads", label: "Inbound leads", priority: "medium", navKeys: ["inbound-leads"] },
  { key: "reach", label: "Reach (outbound)", priority: "medium", navKeys: ["outbound-leads"] },
  { key: "templates", label: "Templates", priority: "medium", navKeys: ["templates"] },
  { key: "numbers", label: "Numbers pool", priority: "medium", navKeys: ["numbers-pool"] },
  { key: "qr-links", label: "QR and links", priority: "low", navKeys: ["qr-links"] },
  { key: "brain", label: "Anril Brain, scoring and teach", priority: "medium", navKeys: ["anril-brain", "couldnt-answer", "ai-report-card", "questions-scoring", "teach-offers", "replies-handover"] },
  { key: "knowledge", label: "Knowledge base", priority: "medium", navKeys: ["knowledge-base"] },
  { key: "team", label: "Team", priority: "low", navKeys: ["team"] },
  { key: "staff-attendance", label: "Staff Attendance", priority: "medium", navKeys: ["staff-attendance"] },
  { key: "reports", label: "Reports", priority: "low", navKeys: ["analytics"] },
  { key: "settings", label: "Settings", priority: "low", navKeys: ["settings"] },
];
