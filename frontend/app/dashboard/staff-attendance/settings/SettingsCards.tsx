import Link from "next/link";
import { useId, type ReactNode } from "react";
import { SegmentedControl } from "@/components/ui/SegmentedControl";
import { Select } from "@/components/ui/Select";
import { options } from "../forms";
import { Card, Field } from "../parts";
import { ROOT } from "../tabs";
import { NumberSetting, PhonesSetting, SwitchSetting, TextSetting, TimeSetting, type SettingsForm } from "./fields";
import type { SettingsData } from "./types";

const GRID = "grid gap-4 sm:grid-cols-2";
const AFTER_SHIFT = "After the shift ends. Flexible shift: after their hours are done.";
const MANAGERS = "Each one with a WhatsApp number, only for their own office";

/** Every field of the form, one card per subject. */
export function SettingsCards({ data, f }: { data: SettingsData; f: SettingsForm }) {
  const levels = useId();
  const number = data.values.wa_number;
  return (
    <>
      <Card
        title="Check-in"
        note={<>Shift times and “late after” are set for each shift in <PageLink to="/staff">Staff &amp; shifts</PageLink>.</>}
      >
        <SwitchSetting f={f} name="selfie_on" label="Selfie" hint="Front camera, taken live." />
        <SwitchSetting
          f={f}
          name="wifi_check_on"
          label="Office WiFi check"
          hint={<>Needs the office internet address on <PageLink to="/offices">Offices</PageLink>.</>}
        />
        <SwitchSetting
          f={f}
          name="refuse_outside"
          label="Refuse a check-in that is surely outside the office"
          hint="Surely = outside the office circle even with the GPS error taken off. Field staff are never refused. Off = only flag it."
        />
        <div className={`${GRID} mt-4`}>
          <NumberSetting f={f} name="remind_out_min" label="Remind to check out (minutes)" hint={AFTER_SHIFT} />
          <NumberSetting f={f} name="forgot_out_min" label="Mark “Forgot check-out” (minutes)" hint={AFTER_SHIFT} />
        </div>
        <div className="mt-4 text-sm">
          <p className="font-semibold text-ink">Attendance WhatsApp number</p>
          <p className="mt-1 text-ink-secondary">{number ? `+${number}` : "Not set"}</p>
          <p className="mt-1 text-xs text-ink-muted">
            Staff write to this number, and the office QR opens it. The Anril team sets it: ask them to change it.
            The QR is switched on for each office on <PageLink to="/offices">Offices</PageLink>.
          </p>
        </div>
      </Card>

      <Card title="Weekly off and overtime">
        <div className={GRID}>
          <TextSetting
            f={f}
            name="weekly_off"
            label="Company weekly off"
            placeholder="Empty = no weekly off"
            hint={<>Now: {data.weekly_off_text}. Examples: Sun · Sun, 2nd and 4th Saturday · Sun, alternate Saturday from 2026-12-05 · none.</>}
          />
          <NumberSetting
            f={f}
            name="overtime_min_min"
            label="Overtime counts from (minutes extra in a day)"
            hint="0 = every minute counts. A day with fewer extra minutes has no overtime."
          />
        </div>
        <p className="mt-3 text-xs text-ink-muted">
          The company weekly off is for people and shifts with no rule of their own (<PageLink to="/staff">Staff &amp; shifts</PageLink>).
          The <PageLink to="/roster">roster</PageLink> wins over all of them on its days.
          Overtime is the time worked beyond the shift&apos;s hours, breaks taken off.
        </p>
      </Card>

      <Card title="Pay for working on an off day" note="For the salary file. 1 = one more day's pay. 0 = no extra pay (give comp off).">
        <div className={GRID}>
          <NumberSetting f={f} name="offday_pay_x" label="Weekly off worked: extra × day's pay" />
          <NumberSetting f={f} name="holiday_pay_x" label="Holiday worked: extra × day's pay" />
        </div>
        <p className="mt-3 text-xs text-ink-muted">
          Example: day&apos;s pay ₹600, a Sunday worked at 1.5 = ₹900 extra. Worked less than half the shift = half of it.
        </p>
      </Card>

      <Card title="Surprise checks and alerts">
        <SwitchSetting
          f={f}
          name="surprise_on"
          label="Surprise checks"
          hint="A random “confirm you are in the office” message during the shift. Not for field staff."
        />
        <SwitchSetting f={f} name="alerts_on" label="Instant alerts"
          hint="A WhatsApp message for a suspicious check-in or a missed surprise check." />
        <div className={`${GRID} mt-4`}>
          <NumberSetting f={f} name="surprise_per_day" label="Surprise checks in a shift, at most" hint="From 1 to this number, at random." />
          <NumberSetting f={f} name="surprise_answer_min" label="Minutes to answer" />
          <PhonesSetting f={f} name="alert_to" label="Alerts go to" hint="Empty = the daily summary numbers." />
        </div>
      </Card>

      <Card title="Monday weekly alert" note="Last week's patterns, with the Monday morning summary.">
        <SwitchSetting f={f} name="weekly_on" label="Weekly alert" hint="To the summary numbers and HR." />
        <SwitchSetting f={f} name="weekly_bm_on" label="Also to branch managers" hint={`${MANAGERS}.`} />
        <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <NumberSetting f={f} name="weekly_late_n" label="Late: times or more" />
          <NumberSetting f={f} name="weekly_absent_n" label="Absent: days or more" />
          <NumberSetting f={f} name="weekly_flag_n" label="Flagged: days or more" />
          <NumberSetting f={f} name="weekly_missed_n" label="Surprise checks missed or failed, or more" />
          <NumberSetting f={f} name="weekly_short_n" label="Short hours: days or more" />
        </div>
        <p className="mt-3 text-xs text-ink-muted">
          A name is listed when it reaches the number (the top 5 for each line). Flags: outside the office, not on office WiFi,
          same GPS point, location not clear, no office QR, forgot check-out.
        </p>
      </Card>

      <Card title="Daily summary">
        <SwitchSetting f={f} name="daily_bm_on" label="Also to branch managers" hint={`${MANAGERS}, morning and evening.`} />
        <div className={`${GRID} mt-4`}>
          <PhonesSetting f={f} name="summary_to" label="Daily summary goes to" />
          <div className="grid grid-cols-2 gap-4">
            <TimeSetting f={f} name="summary_morning" label="Morning summary" />
            <TimeSetting f={f} name="summary_evening" label="Evening summary" />
          </div>
        </div>
      </Card>

      <Card
        title="Approvals"
        note={<>Leave types (days in a year, carry forward, comp off) are in <PageLink to="/leave">Leave &amp; requests</PageLink>.</>}
      >
        <div className="mb-4 text-sm">
          <p id={levels} className="mb-1 font-semibold text-ink">Approval levels</p>
          <SegmentedControl
            aria-labelledby={levels}
            value={f.draft.two_level}
            onChange={(value) => f.set("two_level", value)}
            options={options(data.two_level)}
          />
        </div>
        <div className={GRID}>
          <PhonesSetting
            f={f}
            name="leave_to"
            label="Company approver, e.g. HR"
            hint="For offices with no approver, and for branch managers' own leave."
          />
          <PhonesSetting f={f} name="owner_to" label="Top approver, e.g. the owner" hint="HR's own leave goes here." />
          <NumberSetting f={f} name="permission_max_min" label="Longest permission (minutes)" />
        </div>
      </Card>

      <Card
        title="Features"
        note={<>
          The same switches as on <PageLink to="/features">Features</PageLink>. Requests already waiting can still be decided after a
          switch goes off.
        </>}
      >
        <SwitchSetting f={f} name="staff_salary_on" label="Staff see their own salary on WhatsApp" hint="Menu, then Salary details." />
        {data.switches.map((s) => <SwitchSetting key={s.key} f={f} name={s.key} label={s.label} hint={s.note} />)}
      </Card>

      <Card title="Selfies">
        <Field label="Keep selfies for" hint="Older selfies are deleted on their own. Attendance records are always kept." className="max-w-xs">
          <Select
            value={f.draft.keep_selfie_days}
            onChange={(value) => f.set("keep_selfie_days", value)}
            options={options(data.keep_selfie_days)}
          />
        </Field>
      </Card>
    </>
  );
}

function PageLink({ to, children }: { to: string; children: ReactNode }) {
  return <Link href={ROOT + to} className="font-semibold text-primary underline">{children}</Link>;
}
