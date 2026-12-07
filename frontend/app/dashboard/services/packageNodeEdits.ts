import { slugify } from "../settings/slugify";
import { uniqueKey } from "./packageKeys";

export interface IntakeAddon {
  key: string;
  name: string;
  amount_paise: number;
  description: string;
  active: boolean;
  button_label?: string;
}

export interface IntakePackage {
  key: string;
  name: string;
  amount_paise: number;
  description: string;
  active: boolean;
  button_label?: string;
  options?: IntakePackage[];
  addons?: IntakeAddon[];
  /** Top-level packages only: the business this package belongs to. Absent = Shared. */
  business_line_id?: string | null;
}

// Every edit the package editor makes to one node. The whole package tree is saved as one piece and the
// backend reads a top-level package with no business_line_id as Shared, so each of these must hand back
// the node with its label untouched (packageNodeEdits.test.ts checks every one).

const blank = (key: string) => ({ key, name: "", amount_paise: 0, description: "", active: true });

/** Rename on blur: the key follows the name, kept unique among `allKeys`. */
export function commitName(node: IntakePackage, name: string, allKeys: Set<string>): IntakePackage {
  const others = new Set(allKeys);
  others.delete(node.key);
  return { ...node, name, key: uniqueKey(slugify(name) || "package", others) };
}

export const setName = (node: IntakePackage, name: string): IntakePackage => ({ ...node, name });
export const setPriceRupees = (node: IntakePackage, rupees: number): IntakePackage => ({ ...node, amount_paise: Math.round(rupees * 100) });
export const setActive = (node: IntakePackage, active: boolean): IntakePackage => ({ ...node, active });
export const setDescription = (node: IntakePackage, description: string): IntakePackage => ({ ...node, description });
export const setButtonLabel = (node: IntakePackage, label: string): IntakePackage => ({ ...node, button_label: label || undefined });

export function addSubPackage(node: IntakePackage, allKeys: Set<string>): IntakePackage {
  return { ...node, options: [...(node.options ?? []), blank(uniqueKey("package", allKeys))] };
}

export function updateOption(node: IntakePackage, i: number, next: IntakePackage): IntakePackage {
  return { ...node, options: (node.options ?? []).map((o, idx) => (idx === i ? next : o)) };
}

export function removeOption(node: IntakePackage, i: number): IntakePackage {
  const options = (node.options ?? []).filter((_, idx) => idx !== i);
  return { ...node, options: options.length ? options : undefined };
}

export function addAddon(node: IntakePackage, allKeys: Set<string>): IntakePackage {
  return { ...node, addons: [...(node.addons ?? []), blank(uniqueKey("addon", allKeys))] };
}

export function updateAddon(node: IntakePackage, i: number, patch: Partial<IntakeAddon>): IntakePackage {
  return { ...node, addons: (node.addons ?? []).map((a, idx) => (idx === i ? { ...a, ...patch } : a)) };
}

export function removeAddon(node: IntakePackage, i: number): IntakePackage {
  const addons = (node.addons ?? []).filter((_, idx) => idx !== i);
  return { ...node, addons: addons.length ? addons : undefined };
}

/** Set or clear the business. Shared drops the key, like the backend does. */
export function setPackageLine(node: IntakePackage, lineId: string | null): IntakePackage {
  if (lineId) return { ...node, business_line_id: lineId };
  const rest = { ...node };
  delete rest.business_line_id;
  return rest;
}
