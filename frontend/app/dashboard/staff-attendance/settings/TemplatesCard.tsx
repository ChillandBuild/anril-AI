import Link from "next/link";
import { Badge, Card, Empty } from "../parts";
import type { SettingsData } from "./types";

const KIND = { ok: "good", wait: "wait", bad: "bad" } as const;

/** Meta must approve each message we start ourselves. */
export function TemplatesCard({ templates: { rows, checked, error } }: { templates: SettingsData["templates"] }) {
  return (
    <Card
      title="WhatsApp message templates"
      note={"Summaries, alerts and leave updates reach everybody only after Meta approves their template. "
        + "Until then they reach people within 24 hours of their last message. Nothing is sent to WhatsApp for approval until the owner, or someone who manages templates, sends it from Set up templates."}
    >
      {rows.length ? (
        <ul className="divide-y divide-border-subtle text-sm">
          {rows.map((t) => (
            <li key={t.name} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 py-2.5">
              <span className="min-w-0 break-all text-ink">{t.name}</span>
              <Badge kind={KIND[t.state]}>{t.label}</Badge>
              {t.reason ? <span className="w-full text-xs text-ink-muted">Reason: {t.reason}</span> : null}
            </li>
          ))}
        </ul>
      ) : (
        <Empty>No templates yet.</Empty>
      )}
      <p className="mt-3 text-xs text-ink-muted">
        {checked}. {error ? `The last check failed: ${error}. ` : ""}Checked every day.
      </p>
      {rows.some((t) => t.state !== "ok") ? (
        <Link href="/dashboard/templates/setup" className="btn-secondary mt-3 inline-flex min-h-10 items-center">Set up templates</Link>
      ) : null}
    </Card>
  );
}
