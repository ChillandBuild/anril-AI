"use client";

import { formatDate } from "@/lib/utils";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { ArrowRight } from "lucide-react";
import { useNavAccess } from "@/components/nav/useNavAccess";
import { campaignHrefForGroup, savePickedPeopleAsGroup } from "@/lib/customersApi";
import { getPeople, visibleTabs, type CustomersReport, type LabelCount } from "@/lib/reportsApi";
import { stepRateText, stepRates } from "./customersPresentation";
import { PeriodMetrics } from "./PeriodMetrics";
import { ReportFrame, type FrameTools } from "./ReportFrame";
import { Empty, SectionCard } from "./reportsUi";

const LABELS: Record<string, string> = {
  first_chats: "New chats",
  new_chats: "New chats",
  hot: "Hot chats",
  warm: "Warm chats",
  cold: "Cold chats",
  paid: "Paid",
  new_buyers: "First-time buyers",
  repeat_buyers: "Buyers who came back",
};

export function CountBars({ rows, tools }: { rows: LabelCount[]; tools: FrameTools }) {
  const max = Math.max(1, ...rows.map((r) => r.count));
  if (rows.length === 0) return <Empty>Nothing in these days yet.</Empty>;
  return (
    <ul className="space-y-3">
      {rows.map((r) => {
        const open = r.people && r.count > 0 ? () => tools.openPeople(r.people!, r.label) : undefined;
        return (
          <li key={r.key ?? r.label}>
            <div className="mb-1 flex items-baseline justify-between gap-3 font-label text-sm text-on-surface">
              <span>{r.label}</span>
              {open ? (
                <button type="button" onClick={open} aria-label={`${r.label}: ${r.count}. Show the people`} className="font-bold text-primary underline decoration-dotted underline-offset-4">
                  {r.count.toLocaleString("en-IN")}
                </button>
              ) : (
                <span className="font-bold">{r.count.toLocaleString("en-IN")}</span>
              )}
            </div>
            <div className="h-2.5 overflow-hidden rounded-full bg-surface-mid" aria-hidden="true">
              <div className="h-full rounded-full bg-primary" style={{ width: `${Math.max(2, Math.round((r.count / max) * 100))}%` }} />
            </div>
          </li>
        );
      })}
    </ul>
  );
}

function GoneQuiet({ count, query, tools }: { count: number; query: string; tools: FrameTools }) {
  const router = useRouter();
  const { access } = useNavAccess();
  const [busy, setBusy] = useState(false);
  const canOffer = access.can("leads.manage") && visibleTabs(access).includes("campaigns");

  const sendOffer = async () => {
    setBusy(true);
    try {
      const people = await getPeople("gone_quiet", query);
      if (people.length === 0) { toast.error("Nobody to send an offer to right now."); return; }
      const name = `Gone quiet · ${formatDate(new Date(), { short: true })}`;
      const group = await savePickedPeopleAsGroup(people.map((p) => p.lead_id), new Date(), name);
      toast.success(`Saved ${people.length >= 500 ? "the first 500" : people.length} people as ${group.name}`);
      router.push(campaignHrefForGroup(group.id));
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Could not save the group. Try again.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <SectionCard title="Gone quiet" hint="Past customers with no purchase for 60 days. Nothing is sent until you send it from Reach.">
      <p className="font-body text-sm text-on-surface">
        {count.toLocaleString("en-IN")} past {count === 1 ? "customer hasn't" : "customers haven't"} bought in 60 days.
      </p>
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" onClick={() => tools.openPeople({ metric: "gone_quiet" }, "Gone quiet")} className="rounded-xl border border-[#e2e8f0] bg-white px-3 py-2 font-label text-xs font-bold text-[#0A1528] hover:bg-[#f1f5f9]">
          See who
        </button>
        {canOffer && (
          <button type="button" onClick={sendOffer} disabled={busy} className="flex items-center gap-2 rounded-xl bg-primary px-3 py-2 font-label text-xs font-bold text-white hover:bg-primary/90 disabled:opacity-40">
            {busy ? "Saving the group…" : "Send offer"} <ArrowRight size={12} />
          </button>
        )}
      </div>
    </SectionCard>
  );
}

function Funnel({ rows, tools }: { rows: LabelCount[]; tools: FrameTools }) {
  const rates = stepRates(rows);
  return (
    <div>
      <CountBars rows={rows} tools={tools} />
      {rates.length > 0 && (
        <p className="mt-3 font-label text-xs text-[#556274]">
          {rates.map((r) => stepRateText(r, rows[0].label)).join(" · ")}
        </p>
      )}
    </div>
  );
}

export function CustomersTab({ query }: { query: string | null }) {
  return (
    <ReportFrame<CustomersReport> tab="customers" query={query} csvTab="customers">
      {(data, tools) => (
        <div className="space-y-5">
          <PeriodMetrics report={data} tools={tools} labels={LABELS} />
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 lg:gap-6">
            <SectionCard title="From first chat to paid" hint="How many people got to each step.">
              <Funnel rows={data.funnel ?? []} tools={tools} />
            </SectionCard>
            <SectionCard title="Where they came from" hint="How new people found you.">
              <CountBars rows={data.came_from ?? []} tools={tools} />
            </SectionCard>
          </div>
          {(data.lost_reasons?.length ?? 0) > 0 && (
            <SectionCard title="Why they didn't buy" hint="The reason picked when a chat was marked as not buying.">
              <CountBars rows={data.lost_reasons ?? []} tools={tools} />
            </SectionCard>
          )}
          {query && data.gone_quiet && data.gone_quiet.count > 0 && <GoneQuiet count={data.gone_quiet.count} query={query} tools={tools} />}
        </div>
      )}
    </ReportFrame>
  );
}
