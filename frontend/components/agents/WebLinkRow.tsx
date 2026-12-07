"use client";
import { useEffect, useId, useRef, useState } from "react";
import { CheckCircle2, Globe, Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { companionKbApi, type KbCollection } from "@/lib/api";
import { tidyWebsite } from "@/lib/knowledgeWebApi";
import { BTN_SECONDARY, INPUT } from "@/components/agents/ui";

/**
 * "Add from the web": paste one public page, Anril reads its text into the chosen collection as a file.
 * Example: "astrotamil.com/about" into "Jothidar books" → a book "astrotamil.com/about", read like an upload.
 * Uses the same collection and "This file is" choice as the files above. No collection yet → onNeedCollection.
 */
export function WebLinkRow({
  className,
  collection,
  tier,
  onNeedCollection,
  onAdded,
}: {
  className: string;
  collection: KbCollection | null;
  tier: 1 | 2;
  onNeedCollection: () => void;
  onAdded: () => void;
}) {
  const id = useId();
  const [url, setUrl] = useState("");
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState("");
  const [added, setAdded] = useState("");
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  // "Added … to Product guides" must not stay up once another collection is picked.
  const collectionId = collection?.id ?? null;
  useEffect(() => {
    setAdded("");
    setError("");
  }, [collectionId]);

  const add = async (e: React.FormEvent) => {
    e.preventDefault();
    const address = tidyWebsite(url);
    if (!address || adding) return;
    if (!collection) {
      onNeedCollection();
      return;
    }
    setAdding(true);
    setError("");
    setAdded("");
    try {
      const doc = await companionKbApi.addFromWeb({ url: address, collection_id: collection.id, tier });
      if (!alive.current) return;
      setUrl("");
      setAdded(`Added "${doc.title}" to ${collection.name}. Anril is reading it now.`);
      onAdded();
    } catch (err) {
      if (alive.current) setError((err as Error).message || "Couldn't add that page. Please try again.");
    } finally {
      if (alive.current) setAdding(false);
    }
  };

  return (
    <div className={className}>
      <form onSubmit={add} className="min-w-0 flex-1 basis-60">
        <label htmlFor={`${id}-url`} className="flex items-center gap-1.5 text-sm font-semibold text-ink">
          <Globe size={14} aria-hidden="true" className="text-ink-secondary" />
          Add from the web
        </label>
        <p id={`${id}-hint`} className="text-xs text-ink-secondary">
          Paste one public page, like your About or Price page. Anril reads its text like an uploaded file.
        </p>
        <div className="mt-2 flex gap-2">
          <input
            id={`${id}-url`}
            type="text"
            inputMode="url"
            autoComplete="url"
            value={url}
            onChange={(e) => {
              setUrl(e.target.value);
              if (error) setError("");
            }}
            readOnly={adding}
            aria-busy={adding || undefined}
            placeholder="https://yourshop.com/about"
            aria-describedby={`${id}-hint${error ? ` ${id}-msg` : ""}`}
            aria-invalid={error ? true : undefined}
            className={cn(INPUT, "min-w-0 flex-1", error && "border-danger")}
          />
          <button type="submit" disabled={adding || !url.trim()} className={BTN_SECONDARY}>
            {adding ? (
              <span className="inline-flex items-center gap-1.5">
                <Loader2 size={14} className="animate-spin" aria-hidden="true" />
                Reading…
              </span>
            ) : (
              "Add"
            )}
          </button>
        </div>
        {error && (
          <p id={`${id}-msg`} role="alert" className="mt-1.5 text-xs text-danger">
            {error}
          </p>
        )}
        {/* Always in the page, so a screen reader announces the text when it appears. */}
        <p role="status" className={cn("mt-1.5 items-center gap-1 text-xs text-ink-secondary", added && !error ? "flex" : "sr-only")}>
          {added && !error && <CheckCircle2 size={13} aria-hidden="true" className="shrink-0 text-success" />}
          {error ? "" : added}
        </p>
      </form>
    </div>
  );
}
