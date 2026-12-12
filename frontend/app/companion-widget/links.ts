export type TextPart = { text: string; href?: string };

// Only characters a web address may hold unescaped, minus the ones Markdown wraps it in (* ` [ ]). So a Tamil
// ending typed straight after a link ("/pricing-ல") stays out of it.
const LINK_RE = /https?:\/\/[a-z0-9\-._~:/?#@!$&'()+,;=%]+/gi;

/** Leaves out what belongs to the sentence: punctuation, a bracket the address never opened, a wrapping _. */
function trim(url: string, before: string, after: string): string {
  const joined = /[^\x00-\x7F]/.test(after); // a Tamil ending was attached with a hyphen
  for (;;) {
    const last = url[url.length - 1];
    const drop =
      ".,;:!?'".includes(last) ||
      (last === ")" && url.split(")").length > url.split("(").length) ||
      (last === "_" && before === "_") ||
      (last === "-" && joined);
    if (!drop) return url;
    url = url.slice(0, -1);
  }
}

/** Splits a message into plain text and http(s) links. Nothing else ever becomes a link. */
export function splitLinks(message: string): TextPart[] {
  const parts: TextPart[] = [];
  let from = 0;
  for (const match of Array.from(message.matchAll(LINK_RE))) {
    const url = trim(match[0], message[match.index - 1] ?? "", message[match.index + match[0].length] ?? "");
    if (match.index > from) parts.push({ text: message.slice(from, match.index) });
    parts.push({ text: url, href: url });
    from = match.index + url.length;
  }
  if (from < message.length) parts.push({ text: message.slice(from) });
  return parts;
}
