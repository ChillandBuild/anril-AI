"use client";
import { cn } from "@/lib/utils";

/** GST bill / Simple bill. Only a regular shop with its GSTIN saved can make GST bills: a regular shop without one
 * gets the amber "Add GSTIN" note; a composition or unregistered shop makes Simple bills only. */
export function BillTypePicker({
  billType,
  onChange,
  gstinSet,
  gstType = "regular",
}: {
  billType: "gst" | "simple";
  onChange: (t: "gst" | "simple") => void;
  gstinSet: boolean;
  gstType?: "regular" | "composition" | "none";
}) {
  const registered = gstType === "regular";
  return (
    <>
      <div className="mt-3 grid grid-cols-2 gap-2" role="group" aria-label="Bill type">
        {(["gst", "simple"] as const).map((t) => {
          const off = t === "gst" && (!registered || !gstinSet);
          return (
            <button
              key={t}
              type="button"
              disabled={off}
              onClick={() => onChange(t)}
              aria-pressed={billType === t}
              className={cn(
                "rounded-xl border py-2 font-label text-xs font-bold",
                billType === t ? "border-primary bg-primary-50 text-primary-800" : "border-[#e2e8f0] text-[#334155]",
                off && "cursor-not-allowed opacity-50",
              )}
            >
              {t === "gst" ? "GST bill" : "Simple bill"}
            </button>
          );
        })}
      </div>
      {!registered ? (
        <p className="mt-1 text-[11px] text-ink-muted">Your shop doesn&apos;t charge GST, so every bill is a Simple bill.</p>
      ) : !gstinSet && (
        <p className="mt-1 text-[11px] text-amber-800">
          GST bills need your GSTIN.{" "}
          <a href="/dashboard/settings/account" className="font-bold underline">Add GSTIN</a>
        </p>
      )}
    </>
  );
}
