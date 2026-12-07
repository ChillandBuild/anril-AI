/** P112: the read-only "what each role can do" grid. Display only; nothing here changes a permission. */

export type GridRow = { key: string; label: string };
export type GridRole = { id: string; name: string; slug?: string | null; grid?: Record<string, boolean> };
export type GridColumn = { id: string; name: string; can: Record<string, boolean> };

/** Columns for the grid: the owner first (can do everything), then the business's real roles in the order given. */
export function gridColumns(roles: GridRole[], rows: GridRow[]): GridColumn[] {
  const everything = Object.fromEntries(rows.map((r) => [r.key, true]));
  const real = roles
    .filter((r) => r.slug !== "owner")
    .map((r) => ({ id: r.id, name: r.name, can: Object.fromEntries(rows.map((row) => [row.key, r.grid?.[row.key] === true])) }));
  return [{ id: "owner", name: "Owner", can: everything }, ...real];
}

/** The footnote only mentions a role the business actually has. */
export function gridFootnote(roles: GridRole[]): string {
  const has = (name: string) => roles.some((r) => r.name.trim().toLowerCase() === name);
  const parts: string[] = [];
  if (has("team leader")) parts.push("Team leader = staff + sees their telecallers.");
  if (has("telecaller")) parts.push("Telecallers' call lists show only their own calls.");
  return parts.join(" ");
}

/** While the owner's "Only I can see cost price and profit" switch is on, the grid says so: a role that can
 * see money still never sees what the business paid. Empty while the switch is off. */
export function costFootnote(switchOn: boolean, viewerIsOwner: boolean): string {
  if (!switchOn) return "";
  return `Cost price and profit: only ${viewerIsOwner ? "you" : "the owner"} (Settings › Target & profit).`;
}
