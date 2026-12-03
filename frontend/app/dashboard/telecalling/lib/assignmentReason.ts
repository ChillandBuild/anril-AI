const REASON_LABEL: Record<string, string> = {
  created: "On entry", scored: "Scored up", manual: "Manual edit",
  sweep: "Sweep", bot_flow: "Bot flow", ai_agent: "AI agent",
  autopilot: "Autopilot", call_callback: "Call → callback", call_converted: "Call → won",
  caller_unavailable: "Caller away", backlog_claim: "Claimed on login", pool_claim: "Claimed from the pool",
  escalation: "Escalation", round_robin: "Round-robin",
  // Bulk calls: someone pressed 1.
  bulk_call_interested: "Pressed 1 on a bulk call, given automatically",
  bulk_call_connect: "Pressed 1 on a bulk call, connected live",
  // Call IQ "Leads to call": a whole list given to someone (reason "list_<key>").
  list_hot_chats: "Given from list: Hot chats", list_missed: "Given from list: Missed calls",
  list_forms: "Given from list: Forms", list_uploads: "Given from list: Uploaded lists",
  list_gone_quiet: "Given from list: Gone quiet",
};

/**
 * The plain-words reason shown in the Assignment Log. A lead moved because its telecaller went on leave reads
 * "Moved: Ravi on leave" (the person it was moved away from), or "Moved: on leave" when that name is gone.
 */
export function assignmentReasonLabel(reason: string | null | undefined, previousCallerName?: string | null): string {
  const key = reason || "";
  if (key === "moved_for_leave") {
    const name = (previousCallerName || "").trim();
    return name ? `Moved: ${name} on leave` : "Moved: on leave";
  }
  return REASON_LABEL[key] || reason || "—";
}
