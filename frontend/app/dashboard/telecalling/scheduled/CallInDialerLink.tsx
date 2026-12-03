import Link from "next/link";
import { Phone } from "lucide-react";

type CallbackRef = { id: string; lead_id: string };

/** The Dialer with this lead open and this call-back pinned (CallerView / PhoneCallerView read both). */
export function dialerHref(callback: CallbackRef): string {
  const params = new URLSearchParams({ lead_id: callback.lead_id, callback_job_id: callback.id });
  return `/dashboard/telecalling?${params.toString()}`;
}

/**
 * Call on Scheduled calls opens the Dialer rather than dialing here: the wrap-up form lives only in
 * the Dialer, and it is what closes the call-back or books the retry (Not picked +2h, Busy +30m).
 */
export function CallInDialerLink({ callback }: { callback: CallbackRef }) {
  return (
    <Link
      href={dialerHref(callback)}
      className="flex items-center gap-1.5 px-4 py-2 max-md:min-h-11 max-md:text-sm bg-primary hover:bg-primary-dark text-white rounded-xl font-label text-[10px] font-bold transition-all shadow-sm hover:shadow-md hover:scale-[1.02] active:scale-[0.98]"
    >
      <Phone size={12} className="fill-white text-white" /> Call
    </Link>
  );
}
