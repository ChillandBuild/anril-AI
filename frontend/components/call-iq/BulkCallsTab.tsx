"use client";
import { useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import {
  buildKeyActions,
  defaultScheduleValue,
  estimateCostInr,
  keyRowsProblem,
  ringsTelecaller,
  scheduleIso,
  scheduleProblem,
  voiceCampaigns,
  telecallersOf,
  type CampaignSummary,
  type KeyRow,
  type InterestedAssign,
  type OnInterested,
  type VoiceConfig,
  type VoiceDraft,
  type VoiceRecording,
} from "@/lib/voiceCampaigns";
import {
  aiCreateFields,
  aiProblem,
  defaultAiChoices,
  estimateAiLineInr,
  needsRecording,
  parseMinutes,
  MINUTES_DEFAULT,
  type AiChoices,
  type AiContext,
} from "@/lib/voiceCampaignsAi";
import { copyNote, wizardFromCampaign } from "@/lib/voiceCampaignsCopy";
import { buildConfirmAi, buildStartStep } from "./BulkCallsAiFields";
import { BulkCallsAddNumbers } from "./BulkCallsAddNumbers";
import { BulkCallsHome } from "./BulkCallsHome";
import { BulkCallsResults } from "./BulkCallsResults";
import { StepRecording } from "./BulkCallsRecordingStep";
import { StartFrom, StepAudience, StepConfirm } from "./BulkCallsSteps";
import { useBulkAudience } from "./useBulkAudience";

function errText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Please try again.";
}

/** Call IQ > Bulk Calls: pick people, upload a recording, start, watch the results. */
export function BulkCallsTab() {
  const [config, setConfig] = useState<VoiceConfig | null>(null);
  const [configError, setConfigError] = useState<string | null>(null);
  // 0 = home (campaigns and recordings), 1-3 = the new-campaign steps, 4 = results, 5 = add numbers
  const [step, setStep] = useState<0 | 1 | 2 | 3 | 4 | 5>(0);
  // "+ Add numbers": the campaign getting more people, and the screen Back returns to (home or its results).
  const [addTo, setAddTo] = useState<{ campaign: CampaignSummary; back: 0 | 4 } | null>(null);
  // The list just added, so its results open filtered to it.
  const [pickedBatch, setPickedBatch] = useState<string | null>(null);
  // "Copy settings": the old campaign the wizard was filled from, and the campaigns step 1 offers to copy.
  const [copied, setCopied] = useState<{ fromId: string; recordingId: string | null; recordingGone: boolean; note: string } | null>(null);
  const [oldCampaigns, setOldCampaigns] = useState<CampaignSummary[] | null>(null);
  const [copyError, setCopyError] = useState<string | null>(null);
  const copySeq = useRef(0);   // a newer pick wins over a slower earlier one


  // Step 1: who (a group, a file or pasted numbers, counted as they pick)
  const who = useBulkAudience(!!config?.enabled, voiceCampaigns.preview);
  const preview = who.preview;

  // Step 2: a saved recording and the campaign name
  const [recordingId, setRecordingId] = useState("");
  const [name, setName] = useState("");

  // Step 3: a draft campaign (made on Start, or by "Call the N again")
  const [draft, setDraft] = useState<VoiceDraft | null>(null);
  const [isAgain, setIsAgain] = useState(false);
  const [starting, setStarting] = useState(false);
  const startingRef = useRef(false);
  const touchedRef = useRef(false);
  const [startError, setStartError] = useState<string | null>(null);
  const [onInterested, setOnInterested] = useState<OnInterested>("callback");
  const [interestedAssign, setInterestedAssign] = useState<InterestedAssign>("shared");
  const [keyRows, setKeyRows] = useState<KeyRow[]>([]);
  const [when, setWhen] = useState<"now" | "later">("now");
  const [scheduleAt, setScheduleAt] = useState(defaultScheduleValue);
  // A "call the no-answers again" draft copies its keys from the old campaign: true when one of them rings a telecaller.
  const [againRings, setAgainRings] = useState(false);
  // The AI agent: how the call starts and its choices (only used when the account has the AI switched on).
  const [ai, setAi] = useState<AiChoices>(defaultAiChoices);
  const aiCtx: AiContext = {
    hasGeminiKey: config?.ai?.has_gemini_key ?? false,
    secondAgent: config?.ai?.second_agent ?? false,
    telecallersWithMobile: config ? telecallersOf(config).with_mobile : 0,
    recordingId,
  };

  // Step 4, and a recording picked on Home with "Use in a campaign"
  const [campaignId, setCampaignId] = useState<string | null>(null);
  const [preselectedRecording, setPreselectedRecording] = useState<VoiceRecording | null>(null);

  useEffect(() => {
    let cancelled = false;
    voiceCampaigns.config()
      .then((c) => { if (!cancelled) setConfig(c); })
      .catch((err) => { if (!cancelled) setConfigError(errText(err)); });
    return () => { cancelled = true; };
  }, []);

  // The tiles and the "calls are paused" banner (home) and the "free right now" hint (confirm step) come from
  // config, so it is read again every 30 seconds on those two screens, and at once on reaching the confirm step.
  const enabled = config?.enabled;
  useEffect(() => {
    if (!enabled || (step !== 0 && step !== 3)) return;
    let cancelled = false;
    const refresh = () => {
      voiceCampaigns.config().then((c) => { if (!cancelled) setConfig(c); }).catch(() => {});
    };
    if (step === 3) refresh();
    const timer = setInterval(refresh, 30_000);
    return () => { cancelled = true; clearInterval(timer); };
  }, [enabled, step]);

  async function startCalling() {
    if (startingRef.current) return;
    startingRef.current = true;
    setStarting(true);
    setStartError(null);
    try {
      const problem = !isAgain ? keyRowsProblem(keyRows) : null;
      if (problem) throw new Error(problem);
      const aiIssue = !isAgain && config?.ai?.enabled ? aiProblem(ai, onInterested, aiCtx) : null;
      if (aiIssue) throw new Error(aiIssue);
      // Checked BEFORE the campaign is made: a refused start time must not leave a "Not started" campaign behind.
      const timeProblem = when === "later" ? scheduleProblem(scheduleAt) : null;
      if (timeProblem) throw new Error(timeProblem);
      const at = when === "later" ? scheduleIso(scheduleAt) : null;
      let current = draft;
      if (!current) {
        if (!recordingId && needsRecording(ai)) throw new Error("Pick a recording first.");
        // The keys and the recording are fixed here, when the draft is made; choiceLocked keeps them from changing after.
        const keyActions = buildKeyActions(keyRows);
        current = await voiceCampaigns.create({
          name: name.trim(),
          recording_id: recordingId,
          on_interested: onInterested,
          interested_assign: interestedAssign,
          ...(keyActions ? { key_actions: keyActions } : {}),
          ...aiCreateFields(ai, onInterested),
          ...who.audience(),
        });
        setDraft(current);
      }
      await voiceCampaigns.start(current.id, at ?? undefined);
      setPickedBatch(null);
      setCampaignId(current.id);
      setStep(4);
    } catch (err) {
      setStartError(errText(err));
    } finally {
      startingRef.current = false;
      setStarting(false);
    }
  }

  /** The recording, name, press-1 and keys choices back to blank. The people picked in step 1 stay. */
  function clearSettings() {
    copySeq.current++;
    setCopied(null);
    setCopyError(null);
    setRecordingId("");
    setName("");
    setOnInterested("callback");
    setInterestedAssign("shared");
    setKeyRows([]);
    setAi(defaultAiChoices());
    setPreselectedRecording(null);
  }

  function reset() {
    touchedRef.current = true;
    who.reset();
    setStep(1);
    clearSettings();
    setDraft(null);
    setIsAgain(false);
    setStartError(null);
    setWhen("now");
    setScheduleAt(defaultScheduleValue());
    setAgainRings(false);
    setCampaignId(null);
    setPickedBatch(null);
  }

  /** Fill the wizard from an old campaign; its name and people are not copied. From step 1's "Start from" the
   * people already picked stay; from Home or Results the wizard starts fresh.
   * Example: "New year offer" -> recording anril picked, 2 = call back, 9 = stop, press 1 -> call-back list. */
  async function startCopy(c: CampaignSummary, keepAudience: boolean) {
    if (keepAudience) clearSettings(); else reset();
    const seq = copySeq.current;
    let recordings: VoiceRecording[];
    try {
      recordings = await voiceCampaigns.recordings();
    } catch (err) {
      if (seq === copySeq.current) setCopyError(errText(err));
      return;
    }
    if (seq !== copySeq.current) return;
    const got = wizardFromCampaign(c, recordings);
    // The AI agent switched off since: copy it as a recording campaign, as a new one would be.
    if (!config?.ai?.enabled && got.ai.mode === "ai") {
      got.ai = { ...got.ai, mode: "recording" };
      if (got.onInterested === "ai") got.onInterested = "callback";
    }
    setRecordingId(got.recordingId ?? "");
    setOnInterested(got.onInterested);
    setInterestedAssign(got.interestedAssign);
    setKeyRows(got.keyRows);
    setAi(got.ai);
    setCopied({
      fromId: c.id,
      recordingId: got.recordingId,
      recordingGone: got.recordingGone && got.ai.mode !== "ai",
      note: copyNote(c, got, recordings),
    });
  }

  // Step 1 offers the newest 50 campaigns that ran (or were set to run) to copy from.
  useEffect(() => {
    if (step !== 1) return;
    let cancelled = false;
    voiceCampaigns.list()
      .then((r) => { if (!cancelled) setOldCampaigns(r.campaigns.filter((c) => c.status !== "draft").slice(0, 50)); })
      .catch(() => { if (!cancelled) setOldCampaigns([]); });
    return () => { cancelled = true; };
  }, [step]);

  function goHome() {
    reset();
    setStep(0);
    voiceCampaigns.config().then(setConfig).catch(() => {});
  }

  function useRecording(r: VoiceRecording) {
    reset();
    setPreselectedRecording(r);
  }

  function openCampaign(id: string) {
    setCampaignId(id);
    setPickedBatch(null);
    setStep(4);
  }

  function addNumbers(c: CampaignSummary, back: 0 | 4) {
    setAddTo({ campaign: c, back });
    setStep(5);
  }

  function backFromConfirm() {
    setStartError(null);
    // A campaign already made here (a "call again" one, or one whose start failed) is cancelled, so it does not
    // sit in the list as "Not started" for ever. A fresh one is made on the next Start.
    if (draft) voiceCampaigns.stop(draft.id).catch(() => {});
    setDraft(null);
    if (isAgain) {
      setIsAgain(false);
      setStep(4);
    } else {
      setStep(2);
    }
  }

  if (!config) {
    return configError ? (
      <p className="rounded-2xl border border-gray-100 bg-white p-6 font-body text-sm text-red-600 shadow-sm">{configError}</p>
    ) : (
      <p className="flex items-center gap-2 rounded-2xl border border-gray-100 bg-white p-6 font-body text-sm text-gray-500 shadow-sm">
        <Loader2 size={16} className="animate-spin" /> Loading…
      </p>
    );
  }

  if (!config.enabled) {
    return (
      <div className="rounded-2xl border border-gray-100 bg-white p-8 text-center shadow-sm">
        <p className="font-body text-sm text-gray-500">Bulk Calls isn&apos;t switched on for your account yet. Ask the Anril team to turn it on.</p>
      </div>
    );
  }

  return (
    <div className="min-w-0 space-y-4">
      {step === 0 && (
        <BulkCallsHome
          config={config}
          onNewCampaign={() => { reset(); setStep(1); }}
          onUseRecording={useRecording}
          onOpenCampaign={openCampaign}
          onAddNumbers={(c) => addNumbers(c, 0)}
          onCopy={(c) => void startCopy(c, false)}
        />
      )}
      {step === 1 && (
        <StepAudience
          {...who.pickerProps}
          top={oldCampaigns && oldCampaigns.length > 0 ? (
            <StartFrom
              campaigns={oldCampaigns}
              fromId={copied?.fromId ?? null}
              note={copied?.note ?? null}
              error={copyError}
              onBlank={clearSettings}
              onCopy={(id) => { const c = oldCampaigns.find((o) => o.id === id); if (c) void startCopy(c, true); }}
            />
          ) : undefined}
          onNext={() => setStep(2)}
          onCancel={goHome}
        />
      )}
      {step === 2 && (
        <StepRecording
          selectedId={recordingId}
          onSelect={(id) => { touchedRef.current = true; setRecordingId(id); }}
          preselectedRecording={preselectedRecording}
          name={name}
          onName={setName}
          callerId={config.caller_id}
          start={config.ai?.enabled ? buildStartStep({
            ai: config.ai,
            choices: ai,
            onChoices: setAi,
            onMode: (m) => {
              if (m !== "ai") return;
              setKeyRows([]);   // an AI call has no keys to press
              if (onInterested === "ai") setOnInterested("callback");   // a press of 1 cannot go to the AI again
            },
            ctx: aiCtx,
            onInterested,
          }) : undefined}
          copied={copied ? { recordingId: copied.recordingId, recordingGone: copied.recordingGone } : undefined}
          onBack={() => setStep(1)}
          onNext={() => setStep(3)}
        />
      )}
      {step === 3 && (
        <StepConfirm
          people={draft?.total_count ?? preview?.total ?? 0}
          atATime={config.at_a_time}
          minutes={draft?.estimate_minutes ?? preview?.estimate_minutes ?? 0}
          callingHours={config.calling_hours}
          busy={starting}
          error={startError}
          onInterested={onInterested}
          onOnInterested={setOnInterested}
          interestedAssign={interestedAssign}
          onInterestedAssign={setInterestedAssign}
          keyRows={keyRows}
          onKeyRows={setKeyRows}
          telecallers={telecallersOf(config)}
          ai={config.ai?.enabled ? buildConfirmAi({
            ai: config.ai,
            choices: ai,
            onChoices: setAi,
            onInterested,
            telecallersWithMobile: aiCtx.telecallersWithMobile,
            people: draft?.total_count ?? preview?.total ?? 0,
            lineCostInr: estimateAiLineInr(draft?.total_count ?? preview?.total ?? 0, parseMinutes(ai.minutes) ?? MINUTES_DEFAULT),
            atATime: config.at_a_time,
            disabled: starting || draft !== null,
          }) : undefined}
          showChoice={!isAgain}
          choiceLocked={draft !== null}
          when={when}
          onWhen={setWhen}
          scheduleAt={scheduleAt}
          onScheduleAt={setScheduleAt}
          costInr={estimateCostInr(
            draft?.total_count ?? preview?.total ?? 0,
            isAgain ? againRings : ringsTelecaller(onInterested, keyRows),
          )}
          copied={copied !== null && !isAgain}
          onBack={backFromConfirm}
          onStart={() => void startCalling()}
        />
      )}
      {step === 4 && campaignId && (
        <BulkCallsResults
          key={`${campaignId}:${pickedBatch ?? ""}`}
          campaignId={campaignId}
          initialBatch={pickedBatch}
          onNewCampaign={reset}
          onAllCampaigns={goHome}
          onAddNumbers={(c) => addNumbers(c, 4)}
          onCopy={(c) => void startCopy(c, false)}
          onCallAgain={(d, old) => {
            setDraft(d);
            setIsAgain(true);
            setAgainRings(old.on_interested === "connect" || Object.values(old.key_actions ?? {}).includes("connect"));
            setWhen("now");
            setStartError(null);
            setStep(3);
          }}
        />
      )}
      {step === 5 && addTo && (
        <BulkCallsAddNumbers
          key={addTo.campaign.id}
          campaign={addTo.campaign}
          config={config}
          onDone={(id, batchId) => {
            setAddTo(null);
            setCampaignId(id);
            setPickedBatch(batchId);
            setStep(4);
          }}
          onBack={() => {
            const back = addTo.back;
            setAddTo(null);
            if (back === 4) setStep(4); else goHome();
          }}
          onCopy={(c) => { setAddTo(null); void startCopy(c, false); }}
        />
      )}
    </div>
  );
}
