import Link from "next/link";

/** Read-only pointer to the one "Messages go out" setting (Settings > Account). */
export default function MessageHoursLink({ className = "text-[13px] leading-snug text-ink" }: { className?: string }) {
  return (
    <span className={className}>
      Sends within your message hours ·{" "}
      <Link href="/dashboard/settings/account" className="font-semibold text-primary hover:underline">
        Change ›
      </Link>
    </span>
  );
}
