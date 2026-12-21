"use client";

import { useAct, useScreen } from "../context";
import { Card, Empty, NotYet } from "../parts";
import { useAsk } from "../forms";
import { AddOffice } from "./AddOffice";
import type { Radius } from "./fields";
import { OfficeCard, type Office } from "./OfficeCard";

/** views.offices */
interface OfficesData {
  my_ip: string;
  /** what "Use my current address" fills in; "" = this visit's address is no office address */
  my_net: string;
  radius: Radius;
  offices: Office[];
}

export default function OfficesPage() {
  const { data, error, reload } = useScreen<OfficesData>("offices");
  const { act, busy } = useAct(reload);
  const { ask, modal } = useAsk();
  if (!data || error) return <NotYet error={error} onRetry={() => void reload()} />;

  return (
    <div className="space-y-4">
      <Card title="Offices" note="Where staff check in: a map point and a circle around it, and if you like the office WiFi and a QR screen.">
        <ul className="list-disc space-y-1.5 pl-5 text-sm text-ink-muted">
          <li>
            Circle: how far from the map point still counts as inside the office (150–200 m suits most offices). The phone&apos;s GPS accuracy is
            allowed for: surely inside is fine, surely outside is refused (Settings), and in between is marked but flagged for you.
          </li>
          <li>
            Office WiFi address: open this page from the office WiFi and press Use my current address. Your current internet address
            is <b className="break-all text-ink">{data.my_ip || "not known"}</b>
            {data.my_net ? "." : ", which is not an office address: open this page from the office WiFi to use it."} IPv6 is matched by the
            office&apos;s network (the first 64 bits), so every phone on the office WiFi counts. Empty = no WiFi check for that office.
          </li>
          <li>
            The address may change (a modem restart, a new one from the provider): the app learns the new one once 3 staff check in inside the
            office circle from it on one day (while the old one stays quiet), clears their flags and tells you once. Learned addresses are
            listed under the office&apos;s own and can be forgotten.
          </li>
          <li>
            Office QR: optional, off by default, only for an office with a screen. When on, staff scan it at check-in and check-out; without
            it the mark is still made, only flagged for review (never refused). Field staff never need it. Open the screen link only on the
            screen inside the office: anyone who has the link can see the code. If it gets out, press New link.
          </li>
        </ul>
      </Card>

      <AddOffice radius={data.radius} myNet={data.my_net} first={!data.offices.length} busy={busy} act={act} />

      {data.offices.length ? (
        data.offices.map((o) => <OfficeCard key={o.id} office={o} radius={data.radius} myNet={data.my_net} busy={busy} act={act} ask={ask} />)
      ) : (
        <Card><Empty>No office saved yet. Marks are saved but flagged until you add one.</Empty></Card>
      )}
      {modal}
    </div>
  );
}
