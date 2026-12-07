/** A friendly name for a WhatsApp template where the owner only needs to know what it is, not its
 *  Meta code name: "Login code, Tamil". The code name belongs in a `title` tooltip. The Templates
 *  pages keep showing the real names. */
const CATEGORY_LABEL: Record<string, string> = {
  AUTHENTICATION: "Login code",
  MARKETING: "Offer",
  UTILITY: "Update",
};

const LANGUAGE_LABEL: Record<string, string> = {
  en: "English", en_US: "English", en_IN: "English", en_GB: "English",
  hi: "Hindi", kn: "Kannada", ml: "Malayalam", ta: "Tamil", te: "Telugu",
  mr: "Marathi", bn: "Bengali", gu: "Gujarati", pa: "Punjabi", ur: "Urdu",
};

export function friendlyTemplateName(
  name: string | null | undefined,
  category: string | null | undefined,
  language: string | null | undefined,
): string {
  const kind = CATEGORY_LABEL[(category ?? "").toUpperCase()];
  if (!kind) return name ?? "—";
  const lang = language ? LANGUAGE_LABEL[language] ?? LANGUAGE_LABEL[language.split("_")[0]] : undefined;
  return lang ? `${kind}, ${lang}` : kind;
}
