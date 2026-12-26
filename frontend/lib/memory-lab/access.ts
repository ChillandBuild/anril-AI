// Who may open Memory Lab. Pure, so every branch is unit-tested. The server-side caller is gate.ts.

export type AccessDecision =
  | "disabled" // the default: the pages do not exist
  | "needs_developer" // switched on: the caller must also pass the developer login check
  | "offline"; // isolated local development, no login, bundled offline data only

export interface AccessInput {
  /** process.env.MEMORY_LAB: unset | "developer" | "offline" */
  mode: string | undefined;
  nodeEnv: string | undefined;
  /** Any hosting platform marker (Vercel, Render). Offline mode never runs on a host. */
  hosted: boolean;
  /** The request's Host header. */
  host: string | null;
  /** X-Forwarded-Host / X-Forwarded-For. Next's own dev server sets these, so they are checked, not banned. */
  forwardedHost: string | null;
  forwardedFor: string | null;
}

const LOOPBACK_HOST = /^(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?$/;
const LOOPBACK_IP = /^(127\.0\.0\.1|::1|::ffff:127\.0\.0\.1)$/;

export function memoryLabAccess(input: AccessInput): AccessDecision {
  if (input.mode === "developer") return "needs_developer";
  if (input.mode !== "offline") return "disabled";
  if (input.nodeEnv !== "development" && input.nodeEnv !== "test") return "disabled";
  if (input.hosted) return "disabled";
  if (!input.host || !LOOPBACK_HOST.test(input.host)) return "disabled";
  if (input.forwardedHost && !LOOPBACK_HOST.test(input.forwardedHost)) return "disabled";
  if (input.forwardedFor && !input.forwardedFor.split(",").every((ip) => LOOPBACK_IP.test(ip.trim()))) return "disabled";
  return "offline";
}
