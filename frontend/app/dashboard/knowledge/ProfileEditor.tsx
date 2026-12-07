"use client";

import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { Save, History, Loader2, ClipboardCopy, AlertTriangle } from "lucide-react";
import { cn } from "@/lib/utils";
import { api } from "@/lib/api";
import { type ProfileResponse, PROFILE_WORD_LIMIT, missingLabels, sectionWordCounts, wordCount } from "./profileSections";
import { PROFILE_PROMPT } from "./kitContent";
import { AutoGrowTextarea } from "./useAutoGrow";

interface ProfileEditorProps {
  canEdit: boolean;
  onOpenHistory: () => void;
  onSaved?: () => void;
}

const CARD = "bg-surface rounded-2xl p-6 md:p-8 border border-surface-mid shadow-sm";

export default function ProfileEditor({ canEdit, onOpenHistory, onSaved }: ProfileEditorProps) {
  const [loading, setLoading] = useState(canEdit);
  const [loadError, setLoadError] = useState(false);
  const [saving, setSaving] = useState(false);
  const [serverError, setServerError] = useState("");
  const [profile, setProfile] = useState<ProfileResponse | null>(null);
  const [saved, setSaved] = useState("");
  const [text, setText] = useState("");

  // Only an owner can read the Profile (the whole route is owner-only), so a manager
  // never calls it: they see the notice below instead of the box.
  useEffect(() => {
    if (!canEdit) return;
    let cancelled = false;
    (async () => {
      try {
        const [p, description] = await Promise.all([api.aiTune.profile(), api.aiTune.description()]);
        if (cancelled) return;
        setProfile(p);
        setSaved(description);
        setText(description.trim() ? description : p.template);
      } catch {
        if (!cancelled) setLoadError(true);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [canEdit]);

  const limit = profile?.hard_limit ?? PROFILE_WORD_LIMIT;
  const words = wordCount(text);
  const over = words > limit;
  // An empty Profile starts as the blank headings; leaving them untouched is not a change.
  const baseline = saved.trim() ? saved : (profile?.template ?? "");
  const dirty = text !== baseline;

  const sections = profile?.sections;
  const aliases = profile?.aliases;
  const { missing, overTarget } = useMemo(() => {
    if (!sections) return { missing: [] as string[], overTarget: [] as { label: string; words: number; limit: number }[] };
    const counts = sectionWordCounts(text, sections, aliases);
    return {
      missing: missingLabels(text, sections, aliases),
      overTarget: sections
        .filter((s) => (counts.words[s.key] ?? 0) > s.word_limit)
        .map((s) => ({ label: s.label, words: counts.words[s.key], limit: s.word_limit })),
    };
  }, [text, sections, aliases]);

  async function handleSave() {
    setSaving(true);
    setServerError("");
    try {
      const res = await api.aiTune.updateDescription(text);
      setSaved(res.description);
      setText(res.description || profile?.template || "");
      toast.success("Profile saved.");
      onSaved?.();
    } catch (e) {
      // The server's own sentence, e.g. "Your Profile is 1001 words; the most is 1,000. Shorten it, then save."
      setServerError(e instanceof Error && e.message ? e.message : "Could not save. Please try again.");
    } finally {
      setSaving(false);
    }
  }

  async function copyPrompt() {
    try {
      await navigator.clipboard.writeText(PROFILE_PROMPT);
      toast.success("Prompt copied. Paste it into ChatGPT.");
    } catch {
      toast.error("Could not copy. Please select the text and copy it yourself.");
    }
  }

  const header = (
    <div>
      <h2 className="font-display text-lg font-bold text-primary">Profile</h2>
      <p className="font-body text-xs text-on-surface-muted mt-1 leading-relaxed">
        One box, eight headings. Write under each heading in your own words; Anril uses your text exactly as you
        wrote it and never rewrites it.
      </p>
    </div>
  );

  if (!canEdit) {
    return (
      <div className={cn(CARD, "space-y-3")}>
        {header}
        <div className="flex items-start gap-2">
          <AlertTriangle size={16} className="text-amber-600 flex-shrink-0 mt-0.5" />
          <p className="font-body text-sm text-on-surface">Only an owner can change the Profile</p>
        </div>
      </div>
    );
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center min-h-[200px]" role="status" aria-label="Loading the Profile">
        <Loader2 size={20} className="animate-spin text-primary" />
      </div>
    );
  }

  if (loadError || !profile) {
    return (
      <div className={cn(CARD, "space-y-2")}>
        {header}
        <p className="font-body text-sm text-red-700" role="alert">
          Could not load the Profile. Please refresh the page.
        </p>
      </div>
    );
  }

  return (
    <div className={cn(CARD, "space-y-4")}>
      {header}

      <div className="flex items-center justify-between gap-3 flex-wrap">
        <span className={cn("font-mono text-xs font-semibold", over ? "text-red-700" : "text-on-surface")}>
          {words.toLocaleString("en-IN")} / {limit.toLocaleString("en-IN")} words
          {over && ` — ${(words - limit).toLocaleString("en-IN")} over`}
        </span>
        <button
          type="button"
          onClick={copyPrompt}
          className="flex items-center gap-2 px-3 py-1.5 bg-surface border border-surface-mid text-on-surface rounded-xl font-label text-xs font-semibold hover:bg-surface-low transition-colors"
        >
          <ClipboardCopy size={13} /> Copy profile prompt
        </button>
      </div>

      <AutoGrowTextarea
        id="profile-text"
        aria-label="Profile"
        value={text}
        minRows={16}
        onChange={(e) => {
          setText(e.target.value);
          setServerError("");
        }}
        className={cn(
          "w-full px-4 py-3.5 rounded-xl bg-surface-low border font-body text-sm leading-relaxed text-on-surface focus:outline-none focus:ring-2 focus:ring-primary/20 transition-colors",
          over ? "border-red-400 focus:border-red-500" : "border-surface-mid focus:border-primary/40",
        )}
      />

      {serverError && (
        <p className="font-body text-sm text-red-700" role="alert">
          {serverError}
        </p>
      )}
      {missing.length > 0 && (
        <p className="font-body text-xs text-on-surface-muted">Missing: {missing.join(", ")}</p>
      )}
      {overTarget.map((s) => (
        <p key={s.label} className="font-body text-xs text-amber-700">
          {s.label} is {s.words} words; about {s.limit} reads best. This is a hint, you can still save.
        </p>
      ))}

      <div className="flex items-center justify-between pt-1">
        <button
          type="button"
          onClick={onOpenHistory}
          className="flex items-center gap-2 px-4 py-2.5 bg-surface border border-surface-mid text-on-surface rounded-xl font-label text-sm font-semibold hover:bg-surface-low transition-colors shadow-sm"
        >
          <History size={14} /> History
        </button>
        <button
          type="button"
          onClick={handleSave}
          disabled={saving || !dirty || over}
          className="flex items-center gap-2 px-5 py-2.5 bg-primary text-white rounded-xl font-label text-sm font-semibold hover:bg-primary/90 disabled:opacity-40 disabled:cursor-not-allowed transition-colors shadow-sm"
        >
          <Save size={14} /> {saving ? "Saving…" : "Save"}
        </button>
      </div>
    </div>
  );
}
