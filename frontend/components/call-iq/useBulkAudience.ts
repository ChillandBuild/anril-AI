"use client";
import { useEffect, useRef, useState } from "react";
import {
  keptColumns,
  parsePastedContacts,
  readContactsCsv,
  voiceCampaigns,
  type VoiceAudience,
  type VoiceAudienceSource,
  type VoiceContact,
  type VoiceGroup,
  type VoicePreview,
} from "@/lib/voiceCampaigns";
import type { AudienceSource } from "./BulkCallsSteps";

function errText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Please try again.";
}

/** "Who should get this call?": a saved group, a CSV file or pasted numbers, counted by `check` as the client
 * picks. Shared by the New campaign wizard (check = preview) and "+ Add numbers" (check = addNumbersPreview).
 * Example: paste 320 numbers -> 600 ms after typing stops, check() says 303 new, 12 already in, 3 do-not-call. */
export function useBulkAudience<P extends VoicePreview>(enabled: boolean, check: (a: VoiceAudience) => Promise<P>) {
  const [source, setSource] = useState<AudienceSource>("group");
  const [groups, setGroups] = useState<VoiceGroup[] | null>(null);
  const [groupsError, setGroupsError] = useState<string | null>(null);
  const [groupId, setGroupId] = useState("");
  const [contacts, setContacts] = useState<VoiceContact[] | null>(null);
  const [fileName, setFileName] = useState<string | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [preview, setPreview] = useState<P | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const previewSeq = useRef(0);
  const sourceRef = useRef<AudienceSource>("group");   // the choice right now, for code that runs after an await
  const fileSeq = useRef(0);
  const [pasteText, setPasteText] = useState("");
  const [pasteError, setPasteError] = useState<string | null>(null);
  const pasteTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const checkRef = useRef(check);
  checkRef.current = check;

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    voiceCampaigns.groups()
      .then((rows) => { if (!cancelled) setGroups(rows); })
      .catch(() => { if (!cancelled) { setGroups([]); setGroupsError("We could not load your groups. Refresh the page to try again."); } });
    return () => { cancelled = true; };
  }, [enabled]);

  useEffect(() => () => { if (pasteTimer.current) clearTimeout(pasteTimer.current); }, []);

  function clearCount() {
    previewSeq.current++;
    setPreview(null);
    setPreviewError(null);
    setPreviewLoading(false);
  }

  async function runPreview(audience: VoiceAudience) {
    const seq = ++previewSeq.current;
    setPreview(null);
    setPreviewError(null);
    setPreviewLoading(true);
    try {
      const p = await checkRef.current(audience);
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
    clearCount();
    if (s === "group" && groupId) void runPreview({ group_id: groupId });
    if (s === "file" && contacts) void runPreview({ contacts });
    if (s === "paste") checkPaste(pasteText);
  }

  /** Count the pasted people. Runs once typing stops (changePaste) or when "Paste numbers" is picked again. */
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
    setPasteText(text);
    setPasteError(null);
    clearCount();
    if (pasteTimer.current) clearTimeout(pasteTimer.current);
    pasteTimer.current = setTimeout(() => checkPaste(text), 600);
  }

  function chooseGroup(id: string) {
    setGroupId(id);
    if (id) void runPreview({ group_id: id });
  }

  async function chooseFile(f: File) {
    const seq = ++fileSeq.current;
    setFileName(f.name);
    setFileError(null);
    setContacts(null);
    clearCount();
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

  /** The people to send, plus where they came from (the results page's "Added" filter). */
  function audience(): VoiceAudience & VoiceAudienceSource {
    if (source === "group") return { group_id: groupId, source_name: groups?.find((g) => g.id === groupId)?.name };
    if (source === "paste") return { contacts: parsePastedContacts(pasteText), source: "paste" };
    return { contacts: contacts ?? [], source: "csv", ...(fileName ? { source_name: fileName.slice(0, 120) } : {}) };
  }

  function reset() {
    previewSeq.current++;
    fileSeq.current++;
    sourceRef.current = "group";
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
  }

  /** The props StepAudience / AudiencePicker take. */
  const pickerProps = {
    groups, groupsError, source, onSource: chooseSource, groupId, onGroup: chooseGroup,
    fileName, onFile: (f: File) => void chooseFile(f), fileError, pasteText, onPaste: changePaste, pasteError,
    keptColumns: source === "file" ? keptColumns(contacts) : [], preview, previewLoading, previewError,
  };

  return { preview, audience, reset, pickerProps };
}
