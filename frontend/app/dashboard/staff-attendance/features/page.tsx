"use client";

import Link from "next/link";
import { useAct, useAttendance, useScreen } from "../context";
import { Card, Empty, NotYet, SwitchRow } from "../parts";
import { ROOT } from "../tabs";

interface Feature {
  key: string;
  label: string;
  note: string;
  on: boolean;
}

interface FeaturesData {
  company: Feature[];
  offices: Feature[];
}

export default function FeaturesPage() {
  const { can } = useAttendance();
  const { data, error, reload } = useScreen<FeaturesData>("features");
  const { act, busy } = useAct(reload);

  // Also when only the reload after a change failed: an old switch position would be wrong.
  if (!data || error) return <NotYet error={error} onRetry={() => void reload()} />;

  // The switch shows what the server last said, so it moves only after the change is saved.
  const row = ({ key, label, note, on }: Feature) => (
    <SwitchRow
      key={key}
      label={label}
      note={note}
      on={on}
      loading={busy === key}
      disabled={busy !== null}
      onChange={(next) => void act("feature", { key, on: next }, { key, done: `${label}: ${next ? "on" : "off"}.` })}
    />
  );

  return (
    <div className="space-y-4">
      <div className="grid items-start gap-4 lg:grid-cols-2">
        <Card title="Company switches" note="For all offices.">{data.company.map(row)}</Card>
        <Card
          title="Office QR"
          note={<>
            One switch for each office. {can("offices") ? <>The screen link is on <PageLink to="/offices">Offices</PageLink>.</> : null}
          </>}
        >
          {data.offices.length ? data.offices.map(row) : <Empty>No offices yet.</Empty>}
        </Card>
      </div>
      <p className="text-sm text-ink-muted">
        Surprise checks, selfie, staff salary view and office QR can also be switched on WhatsApp: menu, then Feature ON/OFF. Requests
        already waiting can still be decided after a switch goes off. Every change is in
        the <PageLink to="/log">Change log</PageLink>.{" "}
        {can("settings") ? <>Numbers and times are in <PageLink to="/settings">Settings</PageLink>.</> : null}
      </p>
    </div>
  );
}

function PageLink({ to, children }: { to: string; children: string }) {
  return <Link href={ROOT + to} className="font-semibold text-primary underline">{children}</Link>;
}
