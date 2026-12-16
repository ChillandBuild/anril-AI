"use client";
import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { API_URL, getAuthHeaders } from "@/lib/api";

export default function PromptTemplatePage() {
  const [template, setTemplate] = useState("");
  const [saved, setSaved] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    (async () => {
      try {
        const auth = await getAuthHeaders();
        const res = await fetch(`${API_URL}/api/v1/operator/prompt-template`, { headers: auth });
        if (!res.ok) throw new Error("Load failed");
        const data = (await res.json()) as { template: string };
        setTemplate(data.template || "");
        setSaved(data.template || "");
      } catch {
        setError("Could not load the master prompt.");
      } finally {
        setLoading(false);
      }
    })();
  }, []);

  async function save() {
    setSaving(true);
    setError(null);
    try {
      const auth = await getAuthHeaders();
      const res = await fetch(`${API_URL}/api/v1/operator/prompt-template`, {
        method: "PUT",
        headers: { "Content-Type": "application/json", ...auth },
        body: JSON.stringify({ template }),
      });
      if (!res.ok) throw new Error("Save failed");
      setSaved(template);
    } catch {
      setError("Could not save the master prompt.");
    } finally {
      setSaving(false);
    }
  }

  if (loading) {
    return (
      <div className="flex items-center gap-2 p-8 text-sm text-ink-muted">
        <Loader2 size={16} className="animate-spin" /> Loading…
      </div>
    );
  }

  return (
    <div className="max-w-4xl space-y-4 p-8">
      <p className="text-xs leading-relaxed text-ink-muted">
        What differs per client is only their own product description, written on their Knowledge Base page.
      </p>

      <textarea
        value={template}
        onChange={(e) => setTemplate(e.target.value)}
        rows={28}
        spellCheck={false}
        className="w-full resize-y rounded-card border border-border bg-white p-4 font-mono text-xs leading-relaxed shadow-sm focus:outline-none focus:ring-1 focus:ring-primary/30"
      />

      {error && <p className="text-xs font-medium text-danger">{error}</p>}

      <div className="flex justify-end">
        <button
          type="button"
          onClick={save}
          disabled={saving || template === saved}
          className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-primary px-3 text-xs font-semibold text-white shadow-sm transition-all hover:opacity-90 disabled:cursor-default disabled:opacity-50"
        >
          {saving && <Loader2 size={14} className="animate-spin" />}
          {saving ? "Saving…" : "Save Master Prompt"}
        </button>
      </div>
    </div>
  );
}
