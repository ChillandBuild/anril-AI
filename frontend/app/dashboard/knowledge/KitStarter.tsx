"use client";

// The Business Kit under the drop zone: three copy-paste prompts, one per place information
// can live in Anril. Full row while the client has no documents; one quiet link afterwards,
// so returning clients aren't shown setup help.

import { useEffect, useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { Check, Copy } from "lucide-react";
import { KNOWLEDGE_PROMPT, PROFILE_PROMPT, SITUATIONS_PROMPT } from "./kitContent";

const COPIED_RESET_MS = 2500;

type Card = {
  key: string;
  title: string;
  blurb: string;
  prompt: string;
  where: string;
  href: string | null; // null = the upload box on this tab
  linkLabel: string;
};

const CARDS: Card[] = [
  {
    key: "profile",
    title: "Profile",
    blurb: "Who you are, how you sound, what Anril must never do.",
    prompt: PROFILE_PROMPT,
    where: "Paste the result into the Profile tab.",
    href: "/dashboard/knowledge",
    linkLabel: "Open Profile",
  },
  {
    key: "situations",
    title: "Situations",
    blurb: "When the customer says this, do that.",
    prompt: SITUATIONS_PROMPT,
    where: "Paste the result into Situations, under Paste many.",
    href: "/dashboard/knowledge?tab=situations",
    linkLabel: "Open Situations",
  },
  {
    key: "knowledge",
    title: "Knowledge",
    blurb: "FAQs, policies and details Anril looks up.",
    prompt: KNOWLEDGE_PROMPT,
    where: "Save the result as a file and upload it above.",
    href: null,
    linkLabel: "",
  },
];

export default function KitStarter({ compact }: { compact: boolean }) {
  const [open, setOpen] = useState(!compact);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  useEffect(() => setOpen(!compact), [compact]);

  async function copyPrompt(card: Card) {
    try {
      await navigator.clipboard.writeText(card.prompt);
      setCopiedKey(card.key);
      toast.success("Copied. Paste it into ChatGPT, Gemini or Claude.");
      setTimeout(() => setCopiedKey((k) => (k === card.key ? null : k)), COPIED_RESET_MS);
    } catch {
      toast.error("Could not copy. Please try again.");
    }
  }

  if (!open) {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="mt-2 inline-flex min-h-8 items-center font-label text-xs font-semibold text-primary hover:underline"
      >
        Need help writing your Profile, Situations or Knowledge?
      </button>
    );
  }

  return (
    <div className="mt-4 w-full text-left">
      <p className="mb-2 text-center font-body text-xs text-on-surface-muted">
        Nothing written yet? Copy a prompt, paste it into ChatGPT, answer its questions, then paste the result back here.
      </p>
      <div className="grid gap-2.5 sm:grid-cols-3">
        {CARDS.map((card) => {
          const copied = copiedKey === card.key;
          return (
            <div key={card.key} className="flex flex-col rounded-xl border border-surface-mid bg-white p-3 shadow-sm">
              <p className="font-label text-xs font-bold text-on-surface">{card.title}</p>
              <p className="mt-0.5 font-body text-xs text-on-surface-muted">{card.blurb}</p>
              <button
                type="button"
                onClick={() => copyPrompt(card)}
                className="mt-2.5 flex w-fit items-center gap-1.5 rounded-lg border border-primary-200 bg-white px-3 py-1.5 font-label text-xs font-semibold text-primary transition-colors hover:bg-primary/5"
              >
                {copied ? <Check size={13} strokeWidth={3} /> : <Copy size={13} />}
                {copied ? "Copied" : "Copy prompt"}
              </button>
              <p className="mt-2 font-body text-[11px] text-on-surface-muted">
                {card.where}{" "}
                {card.href && (
                  <Link href={card.href} className="font-semibold text-primary hover:underline">
                    {card.linkLabel}
                  </Link>
                )}
              </p>
            </div>
          );
        })}
      </div>
    </div>
  );
}
