"use client";

import { useState } from "react";
import useSWR from "swr";
import { toast } from "sonner";
import { Clock, Loader2 } from "lucide-react";
import { api, type OrderRequest } from "@/lib/api";
import { istTime, rupees } from "./orderUi";

function minsLeft(iso: string): number {
  return Math.round((new Date(iso).getTime() - Date.now()) / 60000);
}

/** Under an hour left: the deadline turns amber and says how many minutes. */
function soon(iso: string): boolean {
  return minsLeft(iso) < 60;
}

/** "answer by 4:30 PM", plus "(in 25 min)" when the deadline is under an hour away. */
function answerBy(iso: string): string {
  const time = istTime(iso);       // shop time, whatever the staff browser's timezone
  return soon(iso) ? `answer by ${time} (in ${Math.max(minsLeft(iso), 0)} min)` : `answer by ${time}`;
}

/** Accept orders first: chat orders waiting for this business. Nothing shows while none wait. Accept sends the
 *  customer the pay buttons; Decline tells them. The list refreshes every minute, so a timed-out order leaves. */
export function AcceptRequests({ canManage, onDecided }: { canManage: boolean; onDecided?: () => void }) {
  // Every minute while orders wait; every 5 minutes otherwise (a new one also rings the bell and pushes).
  const { data, mutate } = useSWR("orders-requests", () => api.orders.requests(), {
    refreshInterval: (d) => (d?.requests.length ? 60_000 : 300_000), revalidateOnFocus: true,
  });
  const [busy, setBusy] = useState<{ id: string; accept: boolean } | null>(null);
  const requests: OrderRequest[] = data?.requests ?? [];
  if (!requests.length) return null;

  async function decide(r: OrderRequest, accept: boolean) {
    setBusy({ id: r.id, accept });
    try {
      const out = await api.orders.decideRequest(r.id, accept);
      if (!out.told) {
        toast.warning(`${accept ? "Accepted" : "Declined"}, but WhatsApp didn't deliver the message to ${r.customer}. Please call them.`);
      } else {
        toast.success(accept ? `Accepted. ${r.customer} can pay now.` : `Declined. ${r.customer} was told.`);
      }
      onDecided?.();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Couldn't answer this order. Please try again.");
    } finally {
      setBusy(null);
      await mutate();
    }
  }

  return (
    <section className="rounded-2xl border border-amber-200 bg-amber-50/60 p-4" aria-label="Orders waiting for you to accept">
      <h2 className="flex items-center gap-2 font-label text-sm font-bold text-[#0A1528]">
        <Clock size={16} className="text-amber-700" />
        Waiting for you to accept ({requests.length})
      </h2>
      <p className="mt-0.5 font-body text-xs text-ink-muted">
        The customer pays after you accept. No answer in time cancels the order and tells them.
      </p>
      <ul className="mt-3 space-y-2">
        {requests.map((r) => (
          <li key={r.id} className="flex flex-wrap items-center gap-3 rounded-xl border border-amber-100 bg-white px-3 py-2.5">
            <div className="min-w-0 flex-1 basis-full sm:basis-0">
              <p className="font-label text-sm font-bold text-[#0A1528]">
                {r.customer} · {rupees(r.total_paise)}
              </p>
              <p className="line-clamp-2 font-body text-xs text-ink-muted">
                {r.items} {r.items === 1 ? "item" : "items"} · {r.how}
              </p>
              {/* Own line, never cut: on a phone the address used to push the deadline behind "…". */}
              <p className={`font-body text-xs font-semibold ${soon(r.accept_by) ? "text-amber-700" : "text-ink-muted"}`}>
                {answerBy(r.accept_by)}
              </p>
            </div>
            {canManage && (
              <div className="ml-auto flex gap-2">
                <button type="button" onClick={() => decide(r, false)} disabled={!!busy}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-white px-3 py-2 sm:py-1.5 font-label text-xs font-bold text-[#0A1528] hover:bg-slate-50 disabled:opacity-50">
                  {busy?.id === r.id && !busy.accept && <Loader2 size={13} className="animate-spin" />} Decline
                </button>
                <button type="button" onClick={() => decide(r, true)} disabled={!!busy}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-primary px-3 py-2 sm:py-1.5 font-label text-xs font-bold text-white shadow-sm hover:bg-primary/90 disabled:opacity-50">
                  {busy?.id === r.id && busy.accept && <Loader2 size={13} className="animate-spin" />} Accept
                </button>
              </div>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
