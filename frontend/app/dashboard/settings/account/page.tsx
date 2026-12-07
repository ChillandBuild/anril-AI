"use client";

import { useEffect, useState } from "react";
import { Undo2 } from "lucide-react";
import { toast } from "sonner";
import {
  fetchBillNumbers,
  fetchBusinessDetails,
  imageProblem,
  removeBrandImage,
  saveBillNumber,
  saveBusinessDetails,
  uploadBrandImage,
  withDefaults,
  EMPTY_BUSINESS_DETAILS,
  type BillNumbers,
  type BillNumberSeries,
  type BrandImageKind,
  type BusinessDetails,
} from "@/lib/businessDetailsApi";
import { BUSINESS_DETAILS_GROUPS, BusinessDetailsFields } from "@/components/business-details/BusinessDetailsFields";
import { InvoicePreview } from "@/components/business-details/InvoicePreview";
import { businessDetailErrors, nextNumberProblem } from "@/components/business-details/validate";
import { MessageHoursSection } from "@/components/business-details/MessageHoursSection";
import {
  DEFAULT_MESSAGE_HOURS,
  fetchMessageHours,
  saveMessageHours,
  validateMessageHours,
  type MessageHours,
} from "@/lib/messageHours";
import { KeepsStockSection } from "@/components/business-details/KeepsStockSection";
import { fetchKeepsStock, saveKeepsStock } from "@/lib/keepsStock";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import { SaveButton, SaveStatus } from "../SettingsSection";
import { useSettingsForm } from "../SettingsFormContext";
import { AiraLoader } from "@/components/AiraLoader";

const SERIES: BillNumberSeries[] = ["bill", "credit_note"];
type NextDraft = Record<BillNumberSeries, string>;

function draftOf(numbers: BillNumbers): NextDraft {
  return { bill: String(numbers.bill.next), credit_note: String(numbers.credit_note.next) };
}

/** The part of the details the form edits: pictures and their links are handled on their own. */
function typedFields(d: BusinessDetails) {
  const { has_logo, has_signature, logo_url, signature_url, ...rest } = d;
  void has_logo; void has_signature; void logo_url; void signature_url;
  return rest;
}

export default function AccountSettingsPage() {
  const { canManageSettings } = useSettingsForm();
  const { role, permissions, applyKeepsStock } = useAuthRole();
  // Moving a bill number touches the books: settings AND orders manage (the server checks both).
  const canEditNumbers = canManageSettings && (role === "owner" || permissions.includes("deals.manage"));

  const [profile, setProfile] = useState<BusinessDetails>(EMPTY_BUSINESS_DETAILS);
  const [draft, setDraft] = useState<BusinessDetails>(EMPTY_BUSINESS_DETAILS);
  const [pictures, setPictures] = useState<{ logo: string | null; signature: string | null }>({ logo: null, signature: null });
  const [busyImage, setBusyImage] = useState<BrandImageKind | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved">("idle");
  const [showErrors, setShowErrors] = useState(false);
  const [numbers, setNumbers] = useState<BillNumbers | null>(null);
  const [nextDraft, setNextDraft] = useState<NextDraft>({ bill: "", credit_note: "" });
  const [numberServerErrors, setNumberServerErrors] = useState<Partial<NextDraft>>({});

  // null until loaded: the section stays hidden, and an unloaded value is never saved over the real one.
  const [hours, setHours] = useState<MessageHours | null>(null);
  const [hoursDraft, setHoursDraft] = useState<MessageHours>(DEFAULT_MESSAGE_HOURS);

  // Same rule for "Do you keep stock of goods?": hidden until loaded, applied only on Save.
  const [keeps, setKeeps] = useState<boolean | null>(null);
  const [keepsDraft, setKeepsDraft] = useState(false);

  function adoptNumbers(data: BillNumbers) {
    setNumbers(data);
    setNextDraft(draftOf(data));
  }

  function adopt(data: BusinessDetails, keepDraft = false) {
    setProfile(data);
    if (!keepDraft) setDraft(data);
    setPictures({ logo: data.logo_url ?? null, signature: data.signature_url ?? null });
  }

  useEffect(() => {
    fetchBusinessDetails()
      .then((data) => adopt(data))
      .catch((err) => {
        toast.error(err instanceof Error ? err.message : "Failed to load business details");
      })
      .finally(() => setIsLoading(false));
  }, []);

  useEffect(() => {
    fetchMessageHours()
      .then((h) => {
        setHours(h);
        setHoursDraft(h);
      })
      .catch(() => setHours(null));
  }, []);

  useEffect(() => {
    fetchKeepsStock()
      .then((r) => {
        setKeeps(r.keeps_stock);
        setKeepsDraft(r.keeps_stock);
      })
      .catch(() => setKeeps(null));
  }, []);

  useEffect(() => {
    if (!canEditNumbers) return;
    // Without it the block just shows the prefixes; nothing else on the page depends on it.
    fetchBillNumbers().then(adoptNumbers).catch(() => setNumbers(null));
  }, [canEditNumbers]);

  const changedSeries = numbers ? SERIES.filter((s) => nextDraft[s].trim() !== String(numbers[s].next)) : [];
  const profileDirty = JSON.stringify(typedFields(draft)) !== JSON.stringify(typedFields(profile));
  const hoursDirty = hours !== null && JSON.stringify(hoursDraft) !== JSON.stringify(hours);
  const hoursError = hours !== null ? validateMessageHours(hoursDraft) : null;
  const keepsDirty = keeps !== null && keepsDraft !== keeps;
  const isDirty = profileDirty || changedSeries.length > 0 || hoursDirty || keepsDirty;
  const errors = businessDetailErrors(draft, profile);
  // A number the screen can already tell is wrong blocks Save; the server's own refusal shows until it is retyped.
  const numberProblems: Partial<NextDraft> = {};
  for (const s of changedSeries) {
    const problem = numbers && nextNumberProblem(s, nextDraft[s], numbers[s].next);
    if (problem) numberProblems[s] = problem;
  }
  const numberErrors: Partial<NextDraft> = { ...numberServerErrors, ...(showErrors ? numberProblems : {}) };
  const errorCount = Object.keys(errors).length + Object.keys(numberProblems).length + (hoursError ? 1 : 0);
  const hasErrors = errorCount > 0;
  const previewBillNext = numbers ? (numberProblems.bill ? numbers.bill.next : Number(nextDraft.bill.trim())) : undefined;

  async function handleSave() {
    if (!canManageSettings) return;
    if (hasErrors) {
      setShowErrors(true);
      const n = errorCount;
      toast.error(`${n} field${n === 1 ? " needs" : "s need"} fixing before you can save`);
      requestAnimationFrame(() => document.querySelector("[data-field-error]")?.scrollIntoView({ behavior: "smooth", block: "center" }));
      return;
    }
    setSaveState("saving");
    try {
      if (profileDirty) adopt(await saveBusinessDetails(typedFields(draft)));
    } catch (err) {
      setSaveState("idle");
      toast.error(err instanceof Error ? err.message : "Failed to save business details");
      return;
    }
    if (hoursDirty) {
      try {
        const saved = await saveMessageHours(hoursDraft);
        setHours(saved);
        setHoursDraft(saved);
      } catch (err) {
        setSaveState("idle");
        toast.error(err instanceof Error ? err.message : "Couldn't save when messages go out");
        return;
      }
    }
    if (keepsDirty) {
      try {
        const saved = await saveKeepsStock(keepsDraft);
        setKeeps(saved.keeps_stock);
        setKeepsDraft(saved.keeps_stock);
        applyKeepsStock(saved.keeps_stock);
      } catch (err) {
        setSaveState("idle");
        toast.error(err instanceof Error ? err.message : "Couldn't save the stock setting");
        return;
      }
    }
    // Each changed number goes on its own. A refused one keeps what was typed and shows why under its box.
    const refused: Partial<NextDraft> = {};
    let latest: BillNumbers | null = null;
    for (const s of changedSeries) {
      try {
        latest = await saveBillNumber(s, Number(nextDraft[s].trim()));
      } catch (err) {
        refused[s] = err instanceof Error ? err.message : "Couldn't change this number";
      }
    }
    if (changedSeries.length) {
      const fresh = latest ?? (await fetchBillNumbers().catch(() => null));
      if (fresh) {
        setNumbers(fresh);
        setNextDraft((prev) => ({
          bill: refused.bill ? prev.bill : String(fresh.bill.next),
          credit_note: refused.credit_note ? prev.credit_note : String(fresh.credit_note.next),
        }));
      }
    }
    setNumberServerErrors(refused);
    if (Object.keys(refused).length) {
      setSaveState("idle");
      toast.error(profileDirty ? "Details saved, but a number wasn't changed" : "That number wasn't changed");
      return;
    }
    setSaveState("saved");
    toast.success("Business details saved");
    setTimeout(() => setSaveState("idle"), 2000);
  }

  async function handlePickImage(kind: BrandImageKind, file: File) {
    const problem = imageProblem(file);
    if (problem) {
      toast.error(problem);
      return;
    }
    setBusyImage(kind);
    try {
      // The picture saves on its own; whatever is typed but not saved yet stays as it is.
      adopt(withDefaults(await uploadBrandImage(kind, file)), true);
      toast.success(kind === "logo" ? "Logo saved" : "Signature saved");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Couldn't save the picture");
    } finally {
      setBusyImage(null);
    }
  }

  async function handleRemoveImage(kind: BrandImageKind) {
    setBusyImage(kind);
    try {
      adopt(await removeBrandImage(kind), true);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Couldn't remove the picture");
    } finally {
      setBusyImage(null);
    }
  }

  return (
    <div className="flex flex-wrap items-start gap-4">
      <div className="flex min-w-0 flex-[3_1_560px] flex-col gap-3.5">
        {isLoading ? (
          <div className="rounded-2xl border border-border/70 bg-white p-5">
            <AiraLoader inline className="min-h-[120px]" />
          </div>
        ) : (
          BUSINESS_DETAILS_GROUPS.map((g) => (
            <section key={g.id} className="rounded-2xl border border-border/70 bg-white p-5 shadow-[0_1px_2px_rgba(28,25,23,0.03)]">
              <div className="mb-4">
                <h2 className="font-display text-base font-bold text-ink">{g.title}</h2>
                <p className="font-body text-xs text-ink-secondary">{g.hint}</p>
              </div>
              <BusinessDetailsFields
                group={g.id}
                draft={draft}
                onChange={(patch) => setDraft((prev) => ({ ...prev, ...patch }))}
                errors={showErrors ? errors : {}}
                canManage={canManageSettings}
                logoUrl={pictures.logo}
                signatureUrl={pictures.signature}
                busyImage={busyImage}
                onPickImage={handlePickImage}
                onRemoveImage={handleRemoveImage}
                billNumbers={numbers}
                nextDraft={nextDraft}
                nextErrors={numberErrors}
                canEditNumbers={canEditNumbers && !!numbers}
                onNextChange={(series, value) => {
                  setNextDraft((prev) => ({ ...prev, [series]: value }));
                  setNumberServerErrors((prev) => ({ ...prev, [series]: undefined }));
                }}
              />
            </section>
          ))
        )}

        {!isLoading && hours !== null && (
          <MessageHoursSection value={hoursDraft} onChange={setHoursDraft} canManage={canManageSettings} />
        )}

        {!isLoading && keeps !== null && (
          <KeepsStockSection value={keepsDraft} onChange={setKeepsDraft} canManage={canManageSettings} />
        )}

        <div className="sticky bottom-[calc(var(--mobile-nav-h)+env(safe-area-inset-bottom,0px)+0.5rem)] lg:bottom-3 z-10 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-border/70 bg-white px-4 py-3 shadow-[0_8px_24px_rgba(10,21,40,0.10)]">
          <div className="flex min-h-[20px] items-center">
            <SaveStatus state={saveState} dirty={isDirty} />
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                setDraft(profile);
                if (hours) setHoursDraft(hours);
                if (keeps !== null) setKeepsDraft(keeps);
                if (numbers) setNextDraft(draftOf(numbers));
                setNumberServerErrors({});
                setShowErrors(false);
              }}
              disabled={!isDirty || saveState === "saving" || isLoading}
              className="inline-flex items-center gap-1.5 rounded-xl border border-border px-4 py-2 font-label text-sm font-semibold text-ink transition hover:bg-surface-low disabled:cursor-default disabled:opacity-50"
            >
              <Undo2 size={14} aria-hidden /> Undo
            </button>
            <SaveButton state={saveState} dirty={isDirty} disabled={!canManageSettings || isLoading} onClick={handleSave} />
          </div>
        </div>
      </div>

      <aside className="flex min-w-0 flex-[2_1_380px] flex-col gap-2.5 lg:sticky lg:top-3">
        <div className="flex items-center justify-between">
          <span className="font-label text-xs font-bold uppercase tracking-wider text-ink-secondary">Bill preview</span>
          <span className="font-body text-xs text-ink-secondary">Updates as you type</span>
        </div>
        <InvoicePreview
          details={draft}
          logoUrl={pictures.logo}
          signatureUrl={pictures.signature}
          billNumber={previewBillNext}
        />
      </aside>
    </div>
  );
}
