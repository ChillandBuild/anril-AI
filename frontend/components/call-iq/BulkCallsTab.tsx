"use client";
import { useEffect, useRef, useState } from "react";
import { ChevronDown, Loader2 } from "lucide-react";
import {
  readContactsCsv,
  voiceCampaigns,
  telecallersOf,
  type OnInterested,
  type VoiceAudience,
  type VoiceAudio,
  type VoiceConfig,
  type VoiceContact,
  type VoiceDraft,
  type VoiceGroup,
  type VoicePreview,
} from "@/lib/voiceCampaigns";
import { BulkCallsPast, BulkCallsResults } from "./BulkCallsResults";
import { StepAudience, StepConfirm, StepRecording, type AudienceSource } from "./BulkCallsSteps";

const MAX_AUDIO_BYTES = 5 * 1024 * 1024;

function errText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Please try again.";
}

/** Call IQ > Bulk Calls: pick people, upload a recording, start, watch the results. */
export function BulkCallsTab() {
  const [config, setConfig] = useState<VoiceConfig | null>(null);
  const [configError, setConfigError] = useState<string | null>(null);
  const [step, setStep] = useState<1 | 2 | 3 | 4>(1);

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

  // Step 2: recording and name
  const [audio, setAudio] = useState<VoiceAudio | null>(null);
  const [uploading, setUploading] = useState(false);
  const [audioError, setAudioError] = useState<string | null>(null);
  const [name, setName] = useState("");

  // Step 3: a draft campaign (made on Start, or by "Call the N again")
  const [draft, setDraft] = useState<VoiceDraft | null>(null);
  const [isAgain, setIsAgain] = useState(false);
  const [starting, setStarting] = useState(false);
  const startingRef = useRef(false);
  const touchedRef = useRef(false);
  const [startError, setStartError] = useState<string | null>(null);
  const [onInterested, setOnInterested] = useState<OnInterested>("callback");

  // Step 4 and the past list
  const [campaignId, setCampaignId] = useState<string | null>(null);
  const [showPast, setShowPast] = useState(false);

  useEffect(() => {
    let cancelled = false;
    voiceCampaigns.config()
      .then((c) => { if (!cancelled) setConfig(c); })
      .catch((err) => { if (!cancelled) setConfigError(errText(err)); });
    return () => { cancelled = true; };
  }, []);

  // On open, jump to a campaign that is still running (once, errors ignored).
  useEffect(() => {
    let cancelled = false;
    voiceCampaigns.list()
      .then(({ campaigns }) => {
        const live = campaigns.find((c) => c.status === "running");
        if (live && !cancelled && !touchedRef.current) {
          setCampaignId(live.id);
          setStep(4);
        }
      })
      .catch(() => {});
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!config?.enabled) return;
    let cancelled = false;
    voiceCampaigns.groups()
      .then((rows) => { if (!cancelled) setGroups(rows); })
      .catch(() => { if (!cancelled) { setGroups([]); setGroupsError("We could not load your groups. Refresh the page to try again."); } });
    return () => { cancelled = true; };
  }, [config?.enabled]);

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
    setSource(s);
    previewSeq.current++;
    setPreview(null);
    setPreviewError(null);
    setPreviewLoading(false);
    if (s === "group" && groupId) void runPreview({ group_id: groupId });
    if (s === "file" && contacts) void runPreview({ contacts });
  }

  function chooseGroup(id: string) {
    touchedRef.current = true;
    setGroupId(id);
    if (id) void runPreview({ group_id: id });
  }

  async function chooseFile(f: File) {
    touchedRef.current = true;
    setFileName(f.name);
    setFileError(null);
    setContacts(null);
    previewSeq.current++;
    setPreview(null);
    setPreviewError(null);
    try {
      const rows = await readContactsCsv(f);
      if (rows.length > 5000) {
        setFileError(`This file has ${rows.length.toLocaleString()} people. The most we can call at once is 5,000.`);
        return;
      }
      setContacts(rows);
      void runPreview({ contacts: rows });
    } catch (err) {
      setFileError(errText(err));
    }
  }

  async function pickAudio(f: File) {
    touchedRef.current = true;
    setAudioError(null);
    if (f.size > MAX_AUDIO_BYTES) {
      setAudioError("This recording is bigger than 5 MB. Please choose a smaller .wav or .mp3 file.");
      return;
    }
    setUploading(true);
    try {
      setAudio(await voiceCampaigns.uploadAudio(f));
      setDraft(null);
    } catch (err) {
      setAudioError(errText(err));
    } finally {
      setUploading(false);
    }
  }

  function audience(): VoiceAudience {
    return source === "group" ? { group_id: groupId } : { contacts: contacts ?? [] };
  }

  async function startCalling() {
    if (startingRef.current) return;
    startingRef.current = true;
    setStarting(true);
    setStartError(null);
    try {
      let current = draft;
      if (!current) {
        if (!audio) throw new Error("Upload your recording first.");
        current = await voiceCampaigns.create({
          name: name.trim(),
          audio_url: audio.audio_url,
          ...(audio.audio_seconds != null ? { audio_seconds: audio.audio_seconds } : {}),
          on_interested: onInterested,
          ...audience(),
        });
        setDraft(current);
      }
      await voiceCampaigns.start(current.id);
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
    setStep(1);
    setSource("group");
    setGroupId("");
    setContacts(null);
    setFileName(null);
    setFileError(null);
    setPreview(null);
    setPreviewError(null);
    setPreviewLoading(false);
    setAudio(null);
    setAudioError(null);
    setName("");
    setDraft(null);
    setIsAgain(false);
    setStartError(null);
    setOnInterested("callback");
    setCampaignId(null);
  }

  function openPast(id: string) {
    setCampaignId(id);
    setStep(4);
  }

  function backFromConfirm() {
    setStartError(null);
    if (isAgain) {
      setDraft(null);
      setIsAgain(false);
      setStep(4);
    } else {
      setDraft(null);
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
          preview={preview}
          previewLoading={previewLoading}
          previewError={previewError}
          onNext={() => setStep(2)}
        />
      )}
      {step === 2 && (
        <StepRecording
          audio={audio}
          uploading={uploading}
          error={audioError}
          onPick={(f) => void pickAudio(f)}
          name={name}
          onName={setName}
          callerId={config.caller_id}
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
          telecallers={telecallersOf(config)}
          showChoice={!isAgain}
          choiceLocked={draft !== null}
          onBack={backFromConfirm}
          onStart={() => void startCalling()}
        />
      )}
      {step === 4 && campaignId && (
        <BulkCallsResults
          key={campaignId}
          campaignId={campaignId}
          onNewCampaign={reset}
          onCallAgain={(d) => {
            setDraft(d);
            setIsAgain(true);
            setStartError(null);
            setStep(3);
          }}
        />
      )}

      <div>
        <button
          type="button"
          onClick={() => setShowPast((v) => !v)}
          aria-expanded={showPast}
          className="inline-flex items-center gap-1.5 font-label text-sm font-semibold text-on-surface-muted hover:text-on-surface"
        >
          <ChevronDown size={14} className={showPast ? "rotate-180 transition-transform" : "transition-transform"} />
          Past campaigns
        </button>
        {showPast && <BulkCallsPast onOpen={openPast} />}
      </div>
    </div>
  );
}
