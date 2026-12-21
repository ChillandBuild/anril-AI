"use client";

import { useState, type ReactNode } from "react";
import { ExternalLink } from "lucide-react";
import { SwitchPill } from "@/components/ui/controls";
import { Card } from "../parts";
import type { Changes } from "../context";
import { busyLabel, TextField, type Question } from "../forms";
import { metres, NetField, PointField, RadiusField, type Radius } from "./fields";
import { ScreenLink } from "./ScreenLink";

/** A circle: the office's own map point, or an extra one. */
export interface Spot {
  point: string;
  map: string | null;
  radius_m: number;
}

export interface Office extends Spot {
  id: number;
  name: string;
  office_ips: string;
  learned: { id: number; net: string; text: string }[];
  circles: (Spot & { id: number; name: string })[];
  approver: string;
  qr_on: boolean;
  screen_url: string | null;
}

export interface CardProps extends Changes {
  office: Office;
  radius: Radius;
  myNet: string;
  ask: (q: Question) => void;
}

export function OfficeCard({ office, radius, myNet, busy, act, ask }: CardProps) {
  const remove = () => ask({
    title: `Remove ${office.name}?`, confirm: "Remove office", tone: "danger",
    description: "Its staff stay, without an office: their check-ins are then checked against the first office. Its extra circles and "
      + "learned internet addresses go too. This cannot be undone.",
    run: () => act("office-delete", { id: office.id }, { done: "Office removed." }),
  });
  return (
    <Card
      title={office.name}
      right={(
        <button type="button" className="btn-ghost min-h-10 text-danger" disabled={busy !== null} aria-label={`Remove ${office.name}`}
          onClick={remove}>
          Remove
        </button>
      )}
    >
      <div className="grid gap-5 lg:grid-cols-2">
        <Part title="Where">
          <p className="text-sm text-ink">{office.point} <MapLink spot={office} name={office.name} /></p>
          <RadiusEdit key={office.radius_m} office={office} radius={radius} busy={busy} act={act} />
          <Circles office={office} radius={radius} busy={busy} act={act} ask={ask} />
        </Part>
        <Part title="Office internet">
          <NetEdit key={office.office_ips} office={office} myNet={myNet} busy={busy} act={act} />
          {office.learned.length ? (
            <ul className="space-y-1">
              <li className="text-xs font-semibold text-ink-muted">Learned by the app:</li>
              {office.learned.map((n) => (
                <li key={n.id} className="flex flex-wrap items-center gap-2 text-sm">
                  <span className="break-all font-mono text-ink">{n.net}</span>
                  <span className="text-ink-muted">{n.text}</span>
                  <button type="button" className="btn-ghost min-h-10" disabled={busy !== null} aria-label={`Forget ${n.net}`}
                    onClick={() => ask({ title: `Forget ${n.net}?`, confirm: "Forget it", tone: "danger",
                      description: `Check-ins from this address no longer count as on ${office.name}'s WiFi. If it is right after all, the app `
                        + "learns it again when 3 staff check in from it inside the office.",
                      run: () => act("office-wifi-forget", { id: n.id }, { done: "Address forgotten." }) })}>
                    Forget
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
        </Part>
        <Part title="Leave approver">
          <p className="text-sm text-ink">{office.approver}</p>
        </Part>
        <Part title="Office QR (optional)">
          <div className="flex min-h-10 items-center gap-3">
            <SwitchPill on={office.qr_on} aria-label={`Office QR for ${office.name}`} disabled={busy !== null && busy !== `qr-${office.id}`}
              loading={busy === `qr-${office.id}`}
              onChange={(on) => void act("office-qr", { id: office.id, on },
                { key: `qr-${office.id}`, done: on ? "Office QR on." : "Office QR off." })} />
            <span className="text-sm text-ink">{office.qr_on ? "On" : "Off"}</span>
          </div>
          {office.screen_url ? <ScreenLink office={office} busy={busy} act={act} ask={ask} /> : null}
        </Part>
      </div>
    </Card>
  );
}

function Part({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-2">
      <h3 className="text-sm font-bold text-ink">{title}</h3>
      {children}
    </section>
  );
}

export function MapLink({ spot, name }: { spot: Spot; name: string }) {
  if (!spot.map) return null;
  return (
    <a href={spot.map} target="_blank" rel="noopener noreferrer" aria-label={`Map of ${name} (opens Google Maps)`}
      className="inline-flex min-h-10 items-center gap-1 font-semibold text-primary underline">
      Map <ExternalLink size={14} aria-hidden />
    </a>
  );
}

function RadiusEdit({ office, radius, busy, act }: Pick<CardProps, "office" | "radius" | "busy" | "act">) {
  const [value, setValue] = useState(String(office.radius_m));
  const key = `radius-${office.id}`;
  return (
    <form className="flex items-end gap-2" onSubmit={(e) => {
      e.preventDefault();
      void act("office-radius", { id: office.id, radius_m: value }, { key, done: "Circle saved." });
    }}>
      <RadiusField value={value} onChange={setValue} radius={radius} label={`Circle of ${office.name} (metres)`} />
      <button type="submit" className="btn-secondary min-h-10" disabled={busy !== null || value === String(office.radius_m)}>
        {busyLabel(busy, key, "Save", "Saving…")}
      </button>
    </form>
  );
}

function NetEdit({ office, myNet, busy, act }: Pick<CardProps, "office" | "myNet" | "busy" | "act">) {
  const [value, setValue] = useState(office.office_ips);
  const key = `wifi-${office.id}`;
  return (
    <form className="space-y-2" onSubmit={(e) => {
      e.preventDefault();
      void act("office-wifi", { id: office.id, office_ips: value }, { key, done: "Office WiFi address saved." });
    }}>
      <NetField label={`WiFi address(es) of ${office.name}`} value={value} onChange={setValue} myNet={myNet} office={office.name}
        placeholder="none" />
      <button type="submit" className="btn-secondary min-h-10" disabled={busy !== null || value === office.office_ips}>
        {busyLabel(busy, key, "Save address", "Saving…")}
      </button>
    </form>
  );
}

function Circles({ office, radius, busy, act, ask }: Omit<CardProps, "myNet">) {
  const [adding, setAdding] = useState(false);
  const empty = { name: "", latlng: "", radius_m: String(radius.usual) };
  const [form, setForm] = useState(empty);
  const key = `circle-${office.id}`;
  return (
    <div className="space-y-2">
      {office.circles.length ? <p className="text-xs font-semibold text-ink-muted">Extra circles:</p> : null}
      <ul className="space-y-1">
        {office.circles.map((c) => (
          <li key={c.id} className="flex flex-wrap items-center gap-x-2 text-sm text-ink">
            <span className="font-semibold">{c.name}</span> · {c.point} <MapLink spot={c} name={`${office.name} · ${c.name}`} /> · {c.radius_m} m
            <button type="button" className="btn-ghost min-h-10" disabled={busy !== null}
              aria-label={`Remove circle ${c.name} of ${office.name}`}
              onClick={() => ask({ title: `Remove the circle "${c.name}"?`, confirm: "Remove circle", tone: "danger",
                description: `Check-ins there no longer count as inside ${office.name}.`,
                run: () => act("circle-delete", { id: c.id }, { done: "Circle removed." }) })}>
              Remove
            </button>
          </li>
        ))}
      </ul>
      {adding ? (
        <form className="grid gap-3 rounded-xl border border-border p-3" aria-label={`New circle for ${office.name}`} onSubmit={async (e) => {
          e.preventDefault();
          if (await act("circle-add", { branch_id: office.id, ...form }, { key, done: "Circle added." })) {
            setForm(empty);
            setAdding(false);
          }
        }}>
          <p className="text-xs text-ink-muted">
            For a big site or a second gate. A check-in counts as inside when it is inside any circle of the office.
          </p>
          <TextField label="Circle name" value={form.name} maxLength={40} placeholder="Back gate"
            onChange={(name) => setForm({ ...form, name })} />
          <PointField value={form.latlng} radius={metres(form.radius_m)} placeholder="11.0175, 76.9562"
            onChange={(latlng) => setForm((f) => ({ ...f, latlng }))} />
          <RadiusField value={form.radius_m} radius={radius} onChange={(radius_m) => setForm((f) => ({ ...f, radius_m }))} />
          <div className="flex gap-2">
            <button type="submit" className="btn-primary min-h-10" disabled={busy !== null}>{busyLabel(busy, key, "Add circle", "Saving…")}</button>
            <button type="button" className="btn-ghost min-h-10" onClick={() => setAdding(false)}>Cancel</button>
          </div>
        </form>
      ) : (
        <button type="button" className="btn-secondary min-h-10" aria-label={`Add another circle to ${office.name}`}
          onClick={() => setAdding(true)}>
          Add another circle
        </button>
      )}
    </div>
  );
}
