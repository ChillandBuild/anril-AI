import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { REMINDER_OFF, ReminderHourRow, reminderHourOptions, reminderSelectValue } from "./ReminderHourRow";

describe("ReminderHourRow", () => {
  it("offers Off, then every hour from 6 AM to 11 PM", () => {
    const opts = reminderHourOptions();
    expect(opts[0]).toEqual({ value: REMINDER_OFF, label: "Off" });
    expect(opts.slice(1).map((o) => o.label)).toEqual([
      "6 AM", "7 AM", "8 AM", "9 AM", "10 AM", "11 AM", "12 PM",
      "1 PM", "2 PM", "3 PM", "4 PM", "5 PM", "6 PM", "7 PM", "8 PM", "9 PM", "10 PM", "11 PM",
    ]);
  });

  it("picks 10 AM when nothing was saved, Off when turned off, else the saved hour", () => {
    expect(reminderSelectValue(undefined)).toBe("10");
    expect(reminderSelectValue(null)).toBe(REMINDER_OFF);
    expect(reminderSelectValue(19)).toBe("19");
  });

  it("names the reminder and says it comes through in quiet hours", () => {
    const html = renderToStaticMarkup(<ReminderHourRow value={undefined} onChange={() => {}} />);
    expect(html).toContain("Daily reminder · chats waiting for a person");
    expect(html).toContain("Comes through in quiet hours.");
  });

  it("explains it is off while the 'Nobody replied' alert is switched off", () => {
    const off = renderToStaticMarkup(<ReminderHourRow value={19} alertOff onChange={() => {}} />);
    expect(off).toContain("Off while the “Nobody replied” alert is off.");
    const on = renderToStaticMarkup(<ReminderHourRow value={19} onChange={() => {}} />);
    expect(on).not.toContain("Nobody replied");
  });
});
