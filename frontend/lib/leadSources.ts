/** Plain-words names for where a lead came from (the lead's `source`). One list, used by the dashboard and the dial check. */
export const CHANNEL_LABELS: Record<string, string> = {
  whatsapp: "WhatsApp",
  instagram: "Instagram",
  facebook: "Facebook",
  meta_form: "Instant form",
  telegram: "Telegram",
  upload: "Upload",
  manual: "Manual",
  indiamart: "IndiaMART",
  justdial: "JustDial",
  website: "Website form",
  api: "App / API",
  store: "Shop counter",
  qr: "QR",
};

/** The plain name for a lead source; an unlisted one is shown title-cased ("walk_in" -> "Walk in"). */
export function leadSourceLabel(source: string): string {
  if (Object.prototype.hasOwnProperty.call(CHANNEL_LABELS, source)) return CHANNEL_LABELS[source];
  const words = source.replace(/[_-]+/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}
