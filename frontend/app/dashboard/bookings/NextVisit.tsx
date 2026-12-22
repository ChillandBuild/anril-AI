"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import useSWR from "swr";
import { CalendarClock, CalendarDays } from "lucide-react";
import { toast } from "sonner";
import { useJourneyAccess } from "@/app/dashboard/journeys/access";
import { bookingsApi, type Booking, type NextVisit as SavedVisit, type NextVisitBooking } from "@/lib/bookingsApi";
import { NEXT_VISIT_MAX_DAYS, canSetNextVisit, nextVisitChips, nextVisitDateProblem, nextVisitPrefill } from "./bookingsLogic";
import { addDays, formatDateTime, todayIst } from "./bookingsTime";
import { NewBookingDialog } from "./NewBookingDialog";
import { BTN_PRIMARY, BTN_SECONDARY, INPUT_CLS, Notice, errorText, useBookingsAccess, useBookingsSetup } from "./bookingsUi";
import { cn } from "@/lib/utils";

const LINK_BTN = "text-sm font-bold text-primary-700 hover:underline disabled:opacity-50";
const HELP = "mt-2 text-xs text-ink-muted";

/** After Came: the customer's next visit, either a real booking with a time or only a date. Used on the booking
 *  sheet and on its order page. Shows nothing to people who may not mark this visit. */
export function NextVisit({ booking, onChanged, className }: { booking: NextVisitBooking; onChanged: () => void; className?: string }) {
  const { manage, money } = useBookingsAccess();
  const { canView: canSeeJourneys } = useJourneyAccess();
  const { data: setup } = useBookingsSetup();
  const [saved, setSaved] = useState<SavedVisit | null>(booking.next_visit);
  const [mode, setMode] = useState<"view" | "date" | "time">("view");
  const [changing, setChanging] = useState(false);
  const [date, setDate] = useState("");
  const [busy, setBusy] = useState(false);
  /** Booked, but saving it as the next visit failed: kept here so it can be tried again. */
  const [unsaved, setUnsaved] = useState<{ booking: Booking; why: string } | null>(null);

  useEffect(() => setSaved(booking.next_visit), [booking.next_visit]);

  if (!setup || !canSetNextVisit(booking, { canManage: manage, myResourceId: setup.my_resource_id })) return null;
  const today = todayIst();
  const problem = nextVisitDateProblem(date, today);

  async function save(next: { date?: string; booking_id?: string }, done: string): Promise<string | null> {
    setBusy(true);
    try {
      setSaved(await bookingsApi.setNextVisit(booking.booking_id, next));
      setMode("view");
      setChanging(false);
      setUnsaved(null);
      toast.success(done);
      onChanged();
      return null;
    } catch (err) {
      return errorText(err);
    } finally {
      setBusy(false);
    }
  }

  async function saveOrSay(next: { date?: string }, done: string) {
    const why = await save(next, done);
    if (why) toast.error(why);
  }

  async function link(made: Booking) {
    const why = await save({ booking_id: made.id }, "Next visit saved");
    if (why) {
      setUnsaved({ booking: made, why });
      onChanged();   // the booking itself is on the calendar
    }
  }

  const stays = saved?.booking_id ? "The booking itself stays on the calendar. Move or cancel it in Bookings." : null;

  return (
    <section className={className} aria-label="Next visit">
      <h3 className="mb-2 text-sm font-semibold text-ink">Next visit</h3>

      {unsaved && (
        <div className="mb-3 space-y-2">
          <Notice tone="amber">
            The booking for {formatDateTime(unsaved.booking.start_at)} is made, but it could not be saved as the next visit: {unsaved.why}
          </Notice>
          <div className="flex flex-wrap gap-4">
            <button type="button" className={LINK_BTN} disabled={busy} onClick={() => void link(unsaved.booking)}>Try again</button>
            <button type="button" className={LINK_BTN} disabled={busy} onClick={() => setUnsaved(null)}>Leave it</button>
          </div>
        </div>
      )}

      {saved && !changing ? (
        <>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
            <p className="text-sm font-semibold text-ink">{saved.text}</p>
            <button type="button" className={LINK_BTN} disabled={busy} onClick={() => setChanging(true)}>Change</button>
            <button type="button" className={LINK_BTN} disabled={busy}
              onClick={() => void saveOrSay({}, saved.booking_id ? "Removed from the bill. The booking is still on the calendar." : "Next visit removed")}>
              Remove
            </button>
          </div>
          {saved.booking_id ? <p className={HELP}>They get the usual booking reminder.</p> : <DateHelp link={canSeeJourneys} />}
        </>
      ) : (
        <>
          <div className="flex flex-wrap gap-2">
            {manage && (
              <button type="button" className={BTN_SECONDARY} disabled={busy} onClick={() => setMode("time")}>
                <CalendarClock size={15} aria-hidden /> Pick a time
              </button>
            )}
            <button type="button" className={BTN_SECONDARY} aria-pressed={mode === "date"} disabled={busy} onClick={() => setMode("date")}>
              <CalendarDays size={15} aria-hidden /> Just a date
            </button>
            {changing && (
              <button type="button" className={cn(LINK_BTN, "px-2")} disabled={busy} onClick={() => { setChanging(false); setMode("view"); }}>
                Keep {saved?.text}
              </button>
            )}
          </div>
          {changing && stays && <p className="mt-2 text-xs text-ink-muted">{stays}</p>}
          {mode === "date" && (
            <div className="mt-3 space-y-2">
              <div className="flex flex-wrap gap-2">
                {nextVisitChips(today).map((c) => (
                  <button key={c.label} type="button" aria-pressed={date === c.date} disabled={busy} onClick={() => setDate(c.date)}
                    className={cn("rounded-full border px-3 py-1 text-xs font-bold",
                      date === c.date ? "border-primary bg-primary text-white" : "border-[#e2e8f0] bg-white text-ink hover:bg-[#f8fafc]")}>
                    {c.label}
                  </button>
                ))}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <input type="date" aria-label="Next visit date" value={date} min={addDays(today, 1)} max={addDays(today, NEXT_VISIT_MAX_DAYS)}
                  disabled={busy} onChange={(e) => setDate(e.target.value)} className={cn(INPUT_CLS, "w-44")} />
                <button type="button" className={BTN_PRIMARY} disabled={busy || problem !== null} onClick={() => void saveOrSay({ date }, "Next visit saved")}>
                  {busy ? "Saving…" : "Save"}
                </button>
              </div>
              {date && problem && <p className="text-xs text-rose-700">{problem}</p>}
              <DateHelp link={canSeeJourneys} />
            </div>
          )}
          {mode !== "date" && manage && <p className={HELP}>With a time, they get the usual booking reminder.</p>}
        </>
      )}

      {mode === "time" && (
        <NewBookingDialog
          setup={setup}
          prefill={nextVisitPrefill(booking, setup)}
          canSeeMoney={money}
          onClose={() => setMode("view")}
          onCreated={(made) => {
            setMode("view");
            void link(made);
          }}
        />
      )}
    </section>
  );
}

/** `link`: only for people who can open Journeys. */
function DateHelp({ link }: { link: boolean }) {
  return (
    <p className={HELP}>
      Shows on the bill. To remind them the day before, turn on the{" "}
      {link ? <Link href="/dashboard/journeys" className="font-bold text-primary-700 hover:underline">Next visit journey</Link> : "Next visit journey"}.
    </p>
  );
}

/** The same on an order page, when the order is a booking's. */
export function OrderNextVisit({ orderId }: { orderId: string }) {
  const { view } = useBookingsAccess();
  const { data: booking, mutate } = useSWR(view ? ["bookings/by-order", orderId] : null, () => bookingsApi.byOrder(orderId));
  if (!booking || booking.status !== "came") return null;
  return (
    <NextVisit booking={booking} onChanged={() => void mutate()}
      className="rounded-2xl border border-[#e2e8f0] bg-white p-4 shadow-sm sm:p-5" />
  );
}
