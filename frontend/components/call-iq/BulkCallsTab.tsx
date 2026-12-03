"use client";
import { useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import {
  buildKeyActions,
  defaultScheduleValue,
  estimateCostInr,
  keptColumns,
  keyRowsProblem,
  parsePastedContacts,
  readContactsCsv,
  ringsTelecaller,
  scheduleIso,
  scheduleProblem,
  voiceCampaigns,
  telecallersOf,
  type KeyRow,
  type InterestedAssign,
  type OnInterested,
  type VoiceAudience,
  type VoiceConfig,
  type VoiceContact,
  type VoiceDraft,
  type VoiceGroup,
  type VoicePreview,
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
import { buildConfirmAi, buildStartStep } from "./BulkCallsAiFields";
import { BulkCallsHome } from "./BulkCallsHome";
import { BulkCallsResults } from "./BulkCallsResults";
import { StepRecording } from "./BulkCallsRecordingStep";
import { StepAudience, StepConfirm, type AudienceSource } from "./BulkCallsSteps";

function errText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Please try again.";
}

/** Call IQ > Bulk Calls: pick people, upload a recording, start, watch the results. */
export function BulkCallsTab() {
  const [config, setConfig] = useState<VoiceConfig | null>(null);
  const [configError, setConfigError] = useState<string | null>(null);
  // 0 = home (campaigns and recordings), 1-3 = the new-campaign steps, 4 = results
  const [step, setStep] = useState<0 | 1 | 2 | 3 | 4>(0);

  // Step 1: who
  const [source, setSource] = useState<AudienceSource>("group");
  const [groups, setGroups] = useState<VoiceGroup[] | null>(null);
  const [groupsError, setGroupsError] = useState<string | null>(null);
  const [groupId, setGroupId] = useState("");
  const [contacts, setContacts] = useState<VoiceContact[] | null>(null);
  const [fileName, setFileName] = useState<string | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [preview, setPreview] = useState<VoicePreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const previewSeq = useRef(0);
  const sourceRef = useRef<AudienceSource>("group");   // the choice right now, for code that runs after an await
  const fileSeq = useRef(0);
  const [pasteText, setPasteText] = useState("");
  const [pasteError, setPasteError] = useState<string | null>(null);
  const pasteTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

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

  useEffect(() => {
    if (!config?.enabled) return;
    let cancelled = false;
    voiceCampaigns.groups()
      .then((rows) => { if (!cancelled) setGroups(rows); })
      .catch(() => { if (!cancelled) { setGroups([]); setGroupsError("We could not load your groups. Refresh the page to try again."); } });
    return () => { cancelled = true; };
  }, [config?.enabled]);

  useEffect(() => () => { if (pasteTimer.current) clearTimeout(pasteTimer.current); }, []);

  async function runPreview(audience: VoiceAudience) {
    const seq = ++previewSeq.current;
    setPreview(null);
    setPreviewError(null);
    setPreviewLoading(true);
    try {
      const p = await voiceCampaigns.preview(audience);
      if (seq === previewSeq.current) setPreview(p);
    } catch (err) {
      if (seq === previewSeq.current) setPreviewError(errText(err));
    } finally {
      if (seq === previewSeq.current) setPreviewLoading(false);
    }
  }

  function chooseSource(s: AudienceSource) {
    sourceRef.current = s;
    setSource(s);
    previewSeq.current++;
    setPreview(null);
    setPreviewError(null);
    setPreviewLoading(false);
    if (s === "group" && groupId) void runPreview({ group_id: groupId });
    if (s === "file" && contacts) void runPreview({ contacts });
    if (s === "paste") checkPaste(pasteText);
  }

  /** Count the pasted people. Runs once typing stops (onPaste) or when "Paste numbers" is picked again. */
  function checkPaste(text: string) {
    if (pasteTimer.current) clearTimeout(pasteTimer.current);
    pasteTimer.current = null;
    setPasteError(null);
    if (!text.trim()) return;
    const rows = parsePastedContacts(text);
    if (rows.length === 0) { setPasteError("We could not find a phone number here. Put one number on each line."); return; }
    if (rows.length > 5000) { setPasteError(`This list has ${rows.length.toLocaleString()} people. The most we can call at once is 5,000.`); return; }
    if (sourceRef.current === "paste") void runPreview({ contacts: rows });
  }

  /** Every keypress clears the old count; the new one runs 600 ms after the last keypress, not on each one. */
  function changePaste(text: string) {
    touchedRef.current = true;
    setPasteText(text);
    setPasteError(null);
    previewSeq.current++;
    setPreview(null);
    setPreviewError(null);
    setPreviewLoading(false);
    if (pasteTimer.current) clearTimeout(pasteTimer.current);
    pasteTimer.current = setTimeout(() => checkPaste(text), 600);
  }

  function chooseGroup(id: string) {
    touchedRef.current = true;
    setGroupId(id);
    if (id) void runPreview({ group_id: id });
  }

  async function chooseFile(f: File) {
    touchedRef.current = true;
    const seq = ++fileSeq.current;
    setFileName(f.name);
    setFileError(null);
    setContacts(null);
    previewSeq.current++;
    setPreview(null);
    setPreviewError(null);
    try {
      const rows = await readContactsCsv(f);
      if (seq !== fileSeq.current) return;   // a newer file was picked while this one was being read
      if (rows.length > 5000) {
        setFileError(`This file has ${rows.length.toLocaleString()} people. The most we can call at once is 5,000.`);
        return;
      }
      setContacts(rows);
      // Only count the file when "Upload a file" is still the choice: switching to a group meanwhile must not
      // show the file's numbers under the group. Switching back runs the count then (chooseSource).
      if (sourceRef.current === "file") void runPreview({ contacts: rows });
    } catch (err) {
      if (seq === fileSeq.current) setFileError(errText(err));
    }
  }

  function audience(): VoiceAudience {
    if (source === "group") return { group_id: groupId };
    if (source === "paste") return { contacts: parsePastedContacts(pasteText) };
    return { contacts: contacts ?? [] };
  }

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
          ...audience(),
        });
        setDraft(current);
      }
      await voiceCampaigns.start(current.id, at ?? undefined);
      setCampaignId(current.id);
      setStep(4);
    } catch (err) {
      setStartError(errText(err));
    } finally {
      startingRef.current = false;
      setStarting(false);
    }
  }

  function reset() {
    touchedRef.current = true;
    previewSeq.current++;
    fileSeq.current++;
    sourceRef.current = "group";
    setStep(1);
    setSource("group");
    setGroupId("");
    setContacts(null);
    setFileName(null);
    setFileError(null);
    if (pasteTimer.current) clearTimeout(pasteTimer.current);
    pasteTimer.current = null;
    setPasteText("");
    setPasteError(null);
    setPreview(null);
    setPreviewError(null);
    setPreviewLoading(false);
    setRecordingId("");
    setName("");
    setDraft(null);
    setIsAgain(false);
    setStartError(null);
    setOnInterested("callback");
    setInterestedAssign("shared");
    setKeyRows([]);
    setWhen("now");
    setScheduleAt(defaultScheduleValue());
    setAgainRings(false);
    setAi(defaultAiChoices());
    setCampaignId(null);
    setPreselectedRecording(null);
  }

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
    setStep(4);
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
        />
      )}
      {step === 1 && (
        <StepAudience
          groups={groups}
          groupsError={groupsError}
          source={source}
          onSource={chooseSource}
          groupId={groupId}
          onGroup={chooseGroup}
          fileName={fileName}
          onFile={(f) => void chooseFile(f)}
          fileError={fileError}
          pasteText={pasteText}
          onPaste={changePaste}
          pasteError={pasteError}
          keptColumns={source === "file" ? keptColumns(contacts) : []}
          preview={preview}
          previewLoading={previewLoading}
          previewError={previewError}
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
          onBack={backFromConfirm}
          onStart={() => void startCalling()}
        />
      )}
      {step === 4 && campaignId && (
        <BulkCallsResults
          key={campaignId}
          campaignId={campaignId}
          onNewCampaign={reset}
          onAllCampaigns={goHome}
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

    </div>
  );
}
