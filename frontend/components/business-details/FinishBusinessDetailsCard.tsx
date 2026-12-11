"use client";
import Link from "next/link";
import { ArrowRight, Building2 } from "lucide-react";
import { useBusinessDetailsStatus } from "@/app/dashboard/home/useHomeData";
import type { BusinessDetailsStatus } from "@/lib/businessDetailsApi";

/** The card itself, so it can be drawn without the data call. Hidden when there is no status or it is finished. */
export function FinishBusinessDetailsView({ status }: { status: BusinessDetailsStatus | null | undefined }) {
  if (!status || status.finished) return null;
  return (
    <Link
      href="/dashboard/settings/account"
      className="flex min-h-14 items-center gap-3 rounded-2xl border border-[#e2e8f0] bg-white px-4 py-3 shadow-sm transition-colors hover:border-primary"
    >
      <Building2 size={20} className="shrink-0 text-primary" aria-hidden="true" />
      <span className="min-w-0 flex-1">
        <span className="block font-label text-sm font-bold text-[#13284A]">
          Finish your business details ({status.done} of {status.total} done)
        </span>
        <span className="block font-label text-xs text-[#556274]">
          Your bills show your name, address and GSTIN. Add the missing ones.
        </span>
      </span>
      <span className="shrink-0 text-primary" aria-hidden="true">
        <ArrowRight size={18} />
      </span>
    </Link>
  );
}

/** Home card: "Finish your business details (3 of 4 done)". Only people who can change settings get an answer
 * from the server (403 for the rest), so everyone else sees nothing. Gone once all are filled in. */
export function FinishBusinessDetailsCard() {
  const { data } = useBusinessDetailsStatus();
  return <FinishBusinessDetailsView status={data} />;
}
