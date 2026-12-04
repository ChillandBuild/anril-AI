/** A top-level package's business label. The whole package tree is saved as one piece and the backend
 *  reads a package with no label as Shared, so every edit must carry the label through untouched. */
export function setPackageLine<T extends { business_line_id?: string | null }>(pkg: T, lineId: string | null): T {
  if (lineId) return { ...pkg, business_line_id: lineId };
  const rest = { ...pkg };
  delete rest.business_line_id; // Shared drops the key, like the backend does
  return rest;
}
