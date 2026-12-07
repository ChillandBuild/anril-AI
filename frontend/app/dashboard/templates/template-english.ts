import type { Blocker } from "./template-rules";
import { bodyBlockers, buttonBlockers, footerBlockers, headerBlockers, sampleBlockers } from "./template-rules";
import { detectVariables } from "./types";
import type { Button } from "./types";

/** The English copy of a template is its own template, named "<name>_en" (Meta keeps one name per template here). */

const MAX_NAME = 512;
/** Meta's limit for the message text; the builder and the English panel both use it. */
export const MAX_BODY = 1024;

export function cleanTemplateName(title: string): string {
  return title.toLowerCase().replace(/[^a-z0-9\s_]/g, "").trim().replace(/\s+/g, "_").replace(/_+/g, "_").replace(/^_|_$/g, "");
}

/** "foo" -> "foo_en"; the name is cleaned like the builder does and kept within Meta's 512 characters. */
export function englishName(name: string): string {
  const base = cleanTemplateName(name);
  if (!base) return "";
  return `${base.slice(0, MAX_NAME - 3).replace(/_+$/, "")}_en`;
}

/** Translated words can run longer than the original: the same limits the builder's inputs enforce while typing. */
export function lengthBlockers(
  parts: { header?: string; body: string; footer: string; buttons: { text: string }[] },
  ids: { header: string; body: string; footer: string; button: (i: number) => string },
): Blocker[] {
  const out: Blocker[] = [];
  const header = parts.header ?? "";
  if (header.length > 60) out.push({ fieldId: ids.header, inline: true, message: `The header is ${header.length} letters. Meta allows up to 60. Shorten it.` });
  if (parts.body.length > MAX_BODY) out.push({ fieldId: ids.body, inline: true, message: `The message is ${parts.body.length} letters. Meta allows up to 1,024. Shorten it.` });
  if (parts.footer.length > 60) out.push({ fieldId: ids.footer, inline: true, message: `The footer is ${parts.footer.length} letters. Meta allows up to 60. Shorten it.` });
  parts.buttons.forEach((b, i) => {
    if (b.text.length > 25) out.push({ fieldId: ids.button(i), inline: true, message: `This button text is ${b.text.length} letters. Meta allows up to 25. Shorten it.` });
  });
  return out;
}


export type EnglishDraft = {
  header: string;
  body: string;
  footer: string;
  buttons: Button[];
  bodySamples: Record<number, string>;
  headerSample: string;
};

export const EN_IDS = {
  header: "template-header-en",
  body: "template-body-en",
  footer: "template-footer-en",
  button: (i: number) => `en-btn-label-${i}`,
  bodySample: "template-body-en-sample-",
  headerSample: "template-header-en-sample-1",
};

/** Everything that stops the English copy being sent, using the builder's own rules plus the length limits. */
export function englishBlockers(d: EnglishDraft, hasTextHeader: boolean): Blocker[] {
  const out: Blocker[] = [];
  if (hasTextHeader && d.header.trim()) {
    out.push(...headerBlockers(d.header, EN_IDS.header));
    if (detectVariables(d.header).length === 1 && !d.headerSample.trim()) {
      out.push({ fieldId: EN_IDS.headerSample, inline: true, message: "Add a sample for the header variable." });
    }
  } else if (hasTextHeader) {
    out.push({ fieldId: EN_IDS.header, inline: false, message: "Add the English header text" });
  }
  const body = bodyBlockers(d.body, EN_IDS.body);
  out.push(...body);
  if (!body.length) out.push(...sampleBlockers(d.body, d.bodySamples, EN_IDS.bodySample));
  out.push(...footerBlockers(d.footer, EN_IDS.footer));
  // Only the label can differ in the English copy; links and numbers are copied from the original.
  out.push(...buttonBlockers(d.buttons).filter((b) => b.fieldId.startsWith("btn-label-")).map((b) => ({ ...b, fieldId: b.fieldId.replace("btn-label-", "en-btn-label-") })));
  out.push(...lengthBlockers({ header: hasTextHeader ? d.header : "", body: d.body, footer: d.footer, buttons: d.buttons }, EN_IDS));
  return out;
}

/** The original's words when the English copy was made; used to tell if the original changed since. */
export type EnglishSnapshot = { header: string; body: string; footer: string; buttonCount: number; bodySamples: Record<number, string>; headerSample: string };

export function originalChanged(snap: EnglishSnapshot, now: { header: string; body: string; footer: string; buttonCount: number }): boolean {
  return snap.header.trim() !== now.header.trim() || snap.body.trim() !== now.body.trim() || snap.footer.trim() !== now.footer.trim() || snap.buttonCount !== now.buttonCount;
}

/** What is sent: the English words as edited, but button types and links/numbers always from the live original (by place),
 * and a sample the owner did not touch follows the live original. */
export function liveEnglish(en: EnglishDraft, snap: EnglishSnapshot, live: { buttons: Button[]; bodySamples: Record<number, string>; headerSample: string }): EnglishDraft {
  const bodySamples: Record<number, string> = { ...live.bodySamples };
  for (const [k, v] of Object.entries(en.bodySamples)) {
    if ((snap.bodySamples[Number(k)] ?? "") !== v) bodySamples[Number(k)] = v;
  }
  return {
    ...en,
    buttons: live.buttons.map((b, i) => ({ ...b, text: en.buttons[i]?.text ?? b.text })),
    bodySamples,
    headerSample: en.headerSample !== snap.headerSample ? en.headerSample : live.headerSample,
  };
}
