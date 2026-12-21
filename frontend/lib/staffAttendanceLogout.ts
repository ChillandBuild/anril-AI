/* The attendance panel keeps its own 12-hour login cookie. Logging out of Anril must end that one too, or the next person
 * on a shared computer could open the owner's salaries. */
const KEY = "staff_attendance_origin";

/** Called when the panel opens: only its address is kept, never the sign-in link. */
export function rememberAttendance(link: string) {
  try {
    localStorage.setItem(KEY, new URL(link).origin);
  } catch {
    /* storage is blocked: nothing to remember */
  }
}

export async function logoutAttendance() {
  try {
    const origin = localStorage.getItem(KEY);
    if (!origin) return;
    localStorage.removeItem(KEY);
    // no-cors: the answer is not readable, but the login cookie goes along and is ended. Never holds up Anril's own logout.
    await fetch(`${origin}/admin/logout`, { mode: "no-cors", credentials: "include", keepalive: true, signal: AbortSignal.timeout(3000) });
  } catch {
    /* it ends by itself after 12 hours */
  }
}
