"use client";
import { useState } from "react";
import { AlertTriangle, Link2, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { operatorFetch } from "@/lib/operator";
import { SavedLine } from "./badges";

type SecretMode = "idle" | "confirmReplace" | "revealed" | "paste";

export function PartnerSecretBox({ tenantId, set, savedAt, onSaved }: {
  tenantId: string;
  set: boolean;
  savedAt: string | null;
  onSaved: () => Promise<void>;
}) {
  const [mode, setMode] = useState<SecretMode>("idle");
  const [busy, setBusy] = useState(false);
  const [revealed, setRevealed] = useState("");
  const [pasteDraft, setPasteDraft] = useState("");

  // The one-time value lives only in this component's state: gone on Done or when the page closes.

  async function generate(replace: boolean) {
    setBusy(true);
    try {
      const res = await operatorFetch<{ secret: string; saved_at: string }>(
        `/api/v1/operator/clients/${tenantId}/partner-secret`,
        { method: "POST", body: JSON.stringify({ replace }) },
      );
      setRevealed(res.secret);
      setMode("revealed");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Could not generate the secret.");
      setMode("idle");
      return;
    } finally {
      setBusy(false);
    }
    // Saved already: a failed refresh must not hide the one-time value.
    onSaved().catch(() => toast.error("Saved, but the page did not refresh. Reload to see the status."));
  }

  async function savePasted() {
    const value = pasteDraft.trim();
    if (!value) return;
    setBusy(true);
    try {
      await operatorFetch<{ status: string }>(
        `/api/v1/operator/clients/${tenantId}/config`,
        { method: "PATCH", body: JSON.stringify({ settings: { astro_bridge_secret: value } }) },
      );
      setPasteDraft("");
      setMode("idle");
      await onSaved();
      toast.success("Shared secret saved.");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Failed to save the shared secret.");
    } finally {
      setBusy(false);
    }
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(revealed);
      toast.success("Secret copied.");
    } catch {
      toast.error("Copy failed. Select the text and copy it by hand.");
    }
  }

  function done() {
    setRevealed("");
    setMode("idle");
  }

  const btn = "inline-flex h-10 items-center justify-center gap-1.5 rounded-xl px-4 text-sm font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-60";
  const primary = `${btn} bg-primary text-white hover:bg-primary/90`;
  const quiet = `${btn} border border-border bg-white text-ink hover:bg-surface-low`;
  const replaceWarning = "This client's app will stop being able to send through Anril until their developer puts the new secret on their server.";

  return (
    <div className="rounded-card border border-border bg-white p-4 shadow-sm">
      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
        <span className="flex items-center gap-1.5 text-xs font-medium text-ink-muted">
          <Link2 size={13} /> Shared secret (signing)
        </span>
        <SavedLine set={set} savedAt={savedAt} />
      </div>
      <p className="mb-3 text-[11px] leading-relaxed text-ink-muted">
        The client&apos;s app signs every request to Anril with it (partner sends and the reply callback).
        Their Developer page shows whether it is on file, never its value.
      </p>

      {mode === "revealed" ? (
        <div className="rounded-xl border border-warning/40 bg-warning/5 p-3">
          <p className="mb-2 text-xs font-semibold text-ink">
            Copy it now. It won&apos;t be shown again. Send it to their developer privately.
          </p>
          <code className="block select-all break-all rounded-lg bg-white px-3 py-2 font-mono text-sm text-ink">{revealed}</code>
          <div className="mt-3 flex gap-2">
            <button type="button" onClick={copy} className={primary}>Copy</button>
            <button type="button" onClick={done} className={quiet}>Done</button>
          </div>
        </div>
      ) : mode === "confirmReplace" ? (
        <div className="rounded-xl border border-warning/40 bg-warning/5 p-3">
          <p className="mb-3 text-xs leading-relaxed text-ink">
            <AlertTriangle size={13} className="mr-1 inline text-warning" />
            {replaceWarning} Replace it?
          </p>
          <div className="flex gap-2">
            <button type="button" onClick={() => generate(true)} disabled={busy} className={primary}>
              {busy ? <Loader2 size={16} className="animate-spin" /> : "Yes, replace"}
            </button>
            <button type="button" onClick={() => setMode("idle")} disabled={busy} className={quiet}>Cancel</button>
          </div>
        </div>
      ) : mode === "paste" ? (
        <div className="flex flex-col gap-2">
          {set && <p className="text-[11px] leading-relaxed text-warning">{replaceWarning}</p>}
          <div className="flex flex-col gap-2 md:flex-row">
            <input
              type="password"
              value={pasteDraft}
              onChange={(e) => setPasteDraft(e.target.value)}
              placeholder="Paste the secret their app gave you"
              disabled={busy}
              autoComplete="off"
              className="w-full min-w-0 flex-1 rounded-xl border border-border bg-white px-3 py-2 text-sm text-ink outline-none transition-colors placeholder:text-ink-muted focus:border-primary disabled:opacity-60"
            />
            <button type="button" onClick={savePasted} disabled={busy || !pasteDraft.trim()} className={primary}>
              {busy ? <Loader2 size={16} className="animate-spin" /> : set ? "Replace" : "Save"}
            </button>
            <button type="button" onClick={() => { setPasteDraft(""); setMode("idle"); }} disabled={busy} className={quiet}>Cancel</button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-3">
          {set ? (
            <button type="button" onClick={() => setMode("confirmReplace")} className={quiet}>Replace secret</button>
          ) : (
            <button type="button" onClick={() => generate(false)} disabled={busy} className={primary}>
              {busy ? <Loader2 size={16} className="animate-spin" /> : "Generate secret"}
            </button>
          )}
          <button type="button" onClick={() => setMode("paste")} className="text-xs font-medium text-primary hover:underline">
            or paste a secret their app gave you
          </button>
        </div>
      )}
    </div>
  );
}
