// Use the same digits and punctuation on Node and every browser.
export function ist(value?: string | null): string | null {
  if (!value || !/(Z|[+-]\d\d:\d\d)$/.test(value)) return null;
  const date = new Date(Date.parse(value) + 330 * 60_000);
  if (!Number.isFinite(date.getTime())) return null;
  const [ymd, time] = date.toISOString().split("T");
  return ymd.split("-").reverse().join("/") + ", " + time.slice(0, 8) + " IST";
}
