"use client";
import { useState } from "react";
import { ChevronDown, ChevronRight, Plus, Trash2 } from "lucide-react";
import * as edit from "./packageNodeEdits";
import type { IntakeAddon, IntakePackage } from "./packageNodeEdits";
import { collectAllKeys, hasOversizedLevel, uniqueKey } from "./packageKeys";
import { slugify } from "../settings/slugify";
import { CheckTick } from "@/components/ui/controls";
import { BusinessLineSelect, useBusinessLines } from "@/components/BusinessLineSelect";
import { BusinessBadge } from "@/components/BusinessBadge";

export type { IntakeAddon, IntakePackage };

interface PackageEditorProps {
  packages: IntakePackage[];
  onChange: (packages: IntakePackage[]) => void;
  canManage: boolean;
}

export function PackageEditor({ packages, onChange, canManage }: PackageEditorProps) {
  function addRootPackage() {
    const existing = collectAllKeys(packages);
    const key = uniqueKey("package", existing);
    onChange([...packages, { key, name: "", amount_paise: 0, description: "", active: true }]);
  }

  function updateAt(index: number, next: IntakePackage) {
    onChange(packages.map((p, i) => (i === index ? next : p)));
  }

  function removeAt(index: number) {
    onChange(packages.filter((_, i) => i !== index));
  }

  return (
    <div className="space-y-2">
      {hasOversizedLevel(packages) && (
        <p className="rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs font-body text-amber-800">
          ⚠ One of these menus has more than WhatsApp&apos;s 10-option limit — it will show as
          plain text instead of tappable buttons. Reduce the number of active options here,
          or split them into a sub-package.
        </p>
      )}
      {packages.map((pkg, index) => (
        <PackageNode
          key={pkg.key}
          node={pkg}
          depth={0}
          allKeys={collectAllKeys(packages)}
          onChange={(next) => updateAt(index, next)}
          onRemove={() => removeAt(index)}
          canManage={canManage}
        />
      ))}
      {packages.length === 0 && (
        <p className="font-body text-xs text-ink-muted italic">
          No packages yet — add at least one before enabling.
        </p>
      )}
      {canManage && (
        <button
          type="button"
          onClick={addRootPackage}
          className="inline-flex items-center gap-1 text-xs font-label font-semibold text-primary-600 hover:text-primary-700"
        >
          <Plus size={14} /> Add package
        </button>
      )}
    </div>
  );
}

function PackageNode({
  node, depth, allKeys, onChange, onRemove, canManage,
}: {
  node: IntakePackage; depth: number; allKeys: Set<string>;
  onChange: (next: IntakePackage) => void; onRemove: () => void; canManage: boolean;
}) {
  const [expanded, setExpanded] = useState(true);
  const isLeaf = !node.options || node.options.length === 0;
  const hasAddons = !!node.addons && node.addons.length > 0;

  const commitName = (name: string) => onChange(edit.commitName(node, name, allKeys));
  const setLine = (id: string | null) => onChange(edit.setPackageLine(node, id));
  const addSubPackage = () => onChange(edit.addSubPackage(node, allKeys));
  const updateOption = (i: number, next: IntakePackage) => onChange(edit.updateOption(node, i, next));
  const removeOption = (i: number) => onChange(edit.removeOption(node, i));
  const addAddon = () => onChange(edit.addAddon(node, allKeys));
  const updateAddon = (i: number, patch: Partial<IntakeAddon>) => onChange(edit.updateAddon(node, i, patch));
  const removeAddon = (i: number) => onChange(edit.removeAddon(node, i));

  return (
    <div className="rounded-2xl border border-border bg-surface-subtle p-3 space-y-2" style={{ marginLeft: depth * 20 }}>
      <div className="flex items-center gap-2">
        {(!isLeaf || hasAddons) && (
          <button type="button" onClick={() => setExpanded(e => !e)} className="text-ink-muted">
            {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          </button>
        )}
        <input
          type="text"
          value={node.name}
          onChange={(e) => onChange(edit.setName(node, e.target.value))}
          onBlur={(e) => commitName(e.target.value)}
          placeholder="Package name (e.g. Basic)"
          disabled={!canManage}
          className="flex-1 px-3 py-1.5 rounded-lg border border-border text-sm font-body text-ink bg-white"
        />
        {isLeaf && (
          <input
            type="number"
            min={1}
            value={node.amount_paise ? node.amount_paise / 100 : ""}
            onChange={(e) => onChange(edit.setPriceRupees(node, Number(e.target.value)))}
            placeholder="₹"
            disabled={!canManage}
            className="w-24 px-3 py-1.5 rounded-lg border border-border text-sm font-body text-ink bg-white"
          />
        )}
        <label className="flex items-center gap-1.5 text-xs font-body text-ink-muted whitespace-nowrap">
          <CheckTick checked={node.active} disabled={!canManage} onChange={(next) => onChange(edit.setActive(node, next))} size="sm" />
          Active
        </label>
        {canManage && (
          <button type="button" onClick={onRemove} aria-label="Remove package" className="text-ink-muted hover:text-red-600">
            <Trash2 size={16} />
          </button>
        )}
      </div>

      <input
        type="text"
        value={node.description}
        onChange={(e) => onChange(edit.setDescription(node, e.target.value))}
        placeholder="What's included"
        disabled={!canManage}
        className="w-full px-3 py-1.5 rounded-lg border border-border text-sm font-body text-ink bg-white"
      />

      {depth === 0 && <BusinessRow value={node.business_line_id ?? null} onChange={setLine} canManage={canManage} />}

      {isLeaf && (
        <input
          type="text"
          value={node.button_label ?? ""}
          onChange={(e) => onChange(edit.setButtonLabel(node, e.target.value))}
          placeholder="Short button label (optional, ≤20 chars — falls back to name)"
          maxLength={20}
          disabled={!canManage}
          className="w-full px-3 py-1.5 rounded-lg border border-border text-sm font-body text-ink bg-white"
        />
      )}

      {canManage && (
        <div className="flex gap-3">
          {!hasAddons && (
            <button type="button" onClick={addSubPackage} className="inline-flex items-center gap-1 text-xs font-label font-semibold text-primary-600 hover:text-primary-700">
              <Plus size={12} /> Add sub-package
            </button>
          )}
          {isLeaf && !node.options && (
            <button type="button" onClick={addAddon} className="inline-flex items-center gap-1 text-xs font-label font-semibold text-primary-600 hover:text-primary-700">
              <Plus size={12} /> Add addon
            </button>
          )}
        </div>
      )}

      {expanded && node.options && node.options.length > 0 && (
        <div className="space-y-2 pt-1">
          {node.options.map((opt, i) => (
            <PackageNode
              key={opt.key}
              node={opt}
              depth={depth + 1}
              allKeys={allKeys}
              onChange={(next) => updateOption(i, next)}
              onRemove={() => removeOption(i)}
              canManage={canManage}
            />
          ))}
        </div>
      )}

      {expanded && hasAddons && (
        <div className="space-y-2 pt-1 pl-5 border-l-2 border-border">
          <div className="font-label text-[11px] font-semibold uppercase tracking-wider text-ink-muted">Addons</div>
          {node.addons!.map((addon, i) => (
            <div key={addon.key} className="space-y-1">
              <div className="flex items-center gap-2">
                <input
                  type="text"
                  value={addon.name}
                  onChange={(e) => updateAddon(i, { name: e.target.value })}
                  onBlur={(e) => {
                    const others = new Set(allKeys);
                    others.delete(addon.key);
                    updateAddon(i, { key: uniqueKey(slugify(e.target.value) || "addon", others) });
                  }}
                  placeholder="Addon name"
                  disabled={!canManage}
                  className="flex-1 px-3 py-1.5 rounded-lg border border-border text-sm font-body text-ink bg-white"
                />
                <input
                  type="number"
                  min={0}
                  value={addon.amount_paise ? addon.amount_paise / 100 : ""}
                  onChange={(e) => updateAddon(i, { amount_paise: Math.round(Number(e.target.value) * 100) })}
                  placeholder="+₹"
                  disabled={!canManage}
                  className="w-20 px-3 py-1.5 rounded-lg border border-border text-sm font-body text-ink bg-white"
                />
                <label className="flex items-center gap-1.5 text-xs font-body text-ink-muted">
                  <CheckTick checked={addon.active} disabled={!canManage} onChange={(next) => updateAddon(i, { active: next })} size="sm" />
                  Active
                </label>
                {canManage && (
                  <button type="button" onClick={() => removeAddon(i)} aria-label="Remove addon" className="text-ink-muted hover:text-red-600">
                    <Trash2 size={14} />
                  </button>
                )}
              </div>
              <input
                type="text"
                value={addon.button_label ?? ""}
                onChange={(e) => updateAddon(i, { button_label: e.target.value || undefined })}
                placeholder="Short button label (optional, ≤20 chars — falls back to name)"
                maxLength={20}
                disabled={!canManage}
                className="w-full px-3 py-1.5 rounded-lg border border-border text-sm font-body text-ink bg-white"
              />
            </div>
          ))}
          {canManage && (
            <button type="button" onClick={addAddon} className="inline-flex items-center gap-1 text-xs font-label font-semibold text-primary-600 hover:text-primary-700">
              <Plus size={12} /> Add another addon
            </button>
          )}
        </div>
      )}
    </div>
  );
}

/** Top-level packages only: which business the package belongs to. Hidden when the feature is off. */
function BusinessRow({ value, onChange, canManage }: { value: string | null; onChange: (id: string | null) => void; canManage: boolean }) {
  const biz = useBusinessLines();
  if (!biz.shown) return null;
  return (
    <label className="flex items-center gap-2 text-xs font-body text-ink-muted">
      Business
      {canManage ? (
        <BusinessLineSelect value={value} onChange={onChange} lines={biz.lines} enabled={biz.shown} />
      ) : (
        <BusinessBadge id={value} lines={biz.lines} shown />
      )}
    </label>
  );
}
