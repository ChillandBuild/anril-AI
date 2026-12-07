"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { HelpCircle } from "lucide-react";
import { aiSetupApi } from "@/lib/aiSetupApi";
import { couldntAnswerCountText } from "./couldntAnswerText";
import { ROW_LINK_CLASS } from "./WaitingRow";

/** Knowledge tab: questions Anril could not answer. The count loads quietly; a failure just hides it. */
export function CouldntAnswerCard({ canManage }: { canManage: boolean }) {
  const [count, setCount] = useState<number | null>(null);

  useEffect(() => {
    if (!canManage) return;
    let cancelled = false;
    aiSetupApi
      .couldntAnswer("30d")
      .then((res) => {
        if (!cancelled) setCount(res.questions.length);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [canManage]);

  if (!canManage) return null;
  const countText = couldntAnswerCountText(count);

  return (
    <section className="min-w-0 rounded-2xl border border-border bg-white p-4 sm:p-5">
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-3 gap-y-2">
        <div className="flex min-w-0 flex-1 basis-56 items-start gap-3">
          <HelpCircle size={18} className="mt-0.5 shrink-0 text-ink-secondary" aria-hidden />
          <div className="min-w-0">
            <h2 className="font-display text-sm font-extrabold text-ink">Questions Anril could not answer</h2>
            <p className="mt-0.5 font-body text-xs text-ink-secondary">Most asked first. Teach it once, then test it.</p>
            {countText && <p className="mt-1 font-body text-xs font-semibold text-ink">{countText}</p>}
          </div>
        </div>
        <Link href="/dashboard/brain/couldnt-answer" className={ROW_LINK_CLASS}>
          Teach Anril
        </Link>
      </div>
    </section>
  );
}
