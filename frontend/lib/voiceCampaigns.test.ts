import { describe, expect, it } from "vitest";
import {
  buildKeyActions,
  clockText,
  contactKey,
  looksLikePhone,
  parsePastedContacts,
  defaultScheduleValue,
  estimateCostInr,
  keptColumns,
  keyRowsProblem,
  readContactsCsv,
  ringsTelecaller,
  rupeesText,
  scheduleBounds,
  scheduleIso,
  callingHoursSentence,
  scheduleProblem,
  type KeyRow,
  type VoiceContact,
} from "./voiceCampaigns";

const csv = (text: string) => new File([text], "people.csv", { type: "text/csv" });

describe("contactKey", () => {
  it("lowercases and turns runs of symbols into one underscore", () => {
    expect(contactKey("Due Date (Rs.)")).toBe("due_date_rs");
    expect(contactKey("  Amount  ")).toBe("amount");
  });
  it("rejects empty, digit-first and reserved names", () => {
    expect(contactKey("###")).toBeNull();
    expect(contactKey("2nd offer")).toBeNull();
    expect(contactKey("vc_row")).toBeNull();
    expect(contactKey("VC_LEG")).toBeNull();
  });
  it("cuts to 30 characters", () => {
    expect(contactKey("a".repeat(40))).toBe("a".repeat(30));
  });
});

describe("readContactsCsv extra columns", () => {
  it("keeps phone and name as they are and turns other columns into values", async () => {
    const rows = await readContactsCsv(csv("phone,name,Due Date,Amount\n+919876543210,Ravi,5 Dec,1200\n+919876543211,,,\n"));
    expect(rows[0]).toEqual({ phone: "+919876543210", name: "Ravi", values: { due_date: "5 Dec", amount: "1200" } });
    expect(rows[1]).toEqual({ phone: "+919876543211" });
  });
  it("takes at most 5 extra columns and skips unusable ones", async () => {
    const rows = await readContactsCsv(csv("phone,vc_row,a,b,c,d,e,f,g,###\n+911,1,1,2,3,4,5,6,7,8\n"));
    expect(Object.keys(rows[0].values ?? {})).toEqual(["a", "b", "c", "d", "e"]);
  });
});

describe("estimateCostInr", () => {
  it("is people times the rate, rounded up to whole rupees", () => {
    expect(estimateCostInr(100, false)).toBe(39);
    expect(estimateCostInr(10, false)).toBe(4);
    expect(estimateCostInr(0, false)).toBe(0);
  });
  it("doubles when a press rings a telecaller", () => {
    expect(estimateCostInr(100, true)).toBe(78);
  });
});

describe("buildKeyActions", () => {
  it("keeps filled rows, drops half-filled rows and key 1, keeps the first of a repeated key", () => {
    const rows: KeyRow[] = [
      { key: "2", action: "connect" },
      { key: "", action: "stop" },
      { key: "1", action: "stop" },
      { key: "2", action: "stop" },
      { key: "9", action: "callback" },
    ];
    expect(buildKeyActions(rows)).toEqual({ "2": "connect", "9": "callback" });
  });
  it("is undefined with no usable rows", () => {
    expect(buildKeyActions([])).toBeUndefined();
    expect(buildKeyActions([{ key: "3", action: "" }])).toBeUndefined();
  });
});

describe("keyRowsProblem and ringsTelecaller", () => {
  it("flags a half-filled row", () => {
    expect(keyRowsProblem([{ key: "3", action: "" }])).toMatch(/Pick a key and an action/);
    expect(keyRowsProblem([{ key: "3", action: "stop" }])).toBeNull();
    expect(keyRowsProblem([])).toBeNull();
  });
  it("is true for press 1 connect or any connect row", () => {
    expect(ringsTelecaller("connect", [])).toBe(true);
    expect(ringsTelecaller("callback", [{ key: "2", action: "connect" }])).toBe(true);
    expect(ringsTelecaller("callback", [{ key: "2", action: "stop" }])).toBe(false);
  });
});

describe("keptColumns", () => {
  it("lists value keys in order, at most 5", () => {
    const contacts: VoiceContact[] = [
      { phone: "1", values: { city: "a", amount: "1" } },
      { phone: "2", values: { a: "x", b: "y", c: "z", d: "w" } },
      { phone: "3" },
    ];
    expect(keptColumns(contacts)).toEqual(["city", "amount", "a", "b", "c"]);
    expect(keptColumns(null)).toEqual([]);
  });
});

describe("schedule helpers (always the India clock, whatever zone the browser is in)", () => {
  it("defaults to tomorrow 10:00 am India time", () => {
    // 31 Dec 2026 20:00 UTC is already 1 Jan 01:30 in India, so "tomorrow" there is 2 Jan
    expect(defaultScheduleValue(new Date("2026-12-31T20:00:00Z"))).toBe("2027-01-02T10:00");
    expect(defaultScheduleValue(new Date("2026-12-01T06:00:00Z"))).toBe("2026-12-02T10:00");
  });
  it("reads the picked time as India time", () => {
    expect(scheduleIso("2026-12-05T10:00")).toBe("2026-12-05T04:30:00.000Z");
    expect(scheduleIso("2026-12-05T10:00:30")).toBe("2026-12-05T04:30:00.000Z");
    expect(scheduleIso("")).toBeNull();
    expect(scheduleIso("nonsense")).toBeNull();
  });
  it("says what is wrong with a start time before anything is sent", () => {
    const now = new Date("2026-12-01T06:00:00Z"); // 11:30 am in India
    expect(scheduleProblem("2026-12-02T10:00", now)).toBeNull();
    expect(scheduleProblem("2026-12-02T20:59", now)).toBeNull();
    expect(scheduleProblem("", now)).toMatch(/Pick the day and time/);
    expect(scheduleProblem("2026-12-01T11:31", now)).toMatch(/few minutes/);
    // The calling-hours window is each business's own setting: only the server judges it (its 400 names the hours).
    expect(scheduleProblem("2026-12-02T08:59", now)).toBeNull();
    expect(scheduleProblem("2026-12-02T23:00", now)).toBeNull();
    expect(scheduleProblem("2027-01-05T10:00", now)).toMatch(/30 days/);
  });
  it("gives the picker its first and last allowed minute on the India clock", () => {
    expect(scheduleBounds(new Date("2026-12-01T06:00:00Z"))).toEqual({ min: "2026-12-01T11:35", max: "2026-12-31T11:30" });
  });
});

describe("rupeesText", () => {
  it("shows the same money the same way everywhere", () => {
    expect(rupeesText(0.39)).toBe("\u20b90.39");
    expect(rupeesText(0)).toBe("\u20b90");
    expect(rupeesText(1234.5)).toBe("\u20b91,234.5");
    expect(rupeesText(undefined)).toBe("\u20b90");
  });
});

describe("clockText", () => {
  it("formats m:ss", () => {
    expect(clockText(37)).toBe("0:37");
    expect(clockText(125)).toBe("2:05");
    expect(clockText(null)).toBeNull();
  });
});

describe("parsePastedContacts (Paste numbers box)", () => {
  it("reads one person per line, with an optional name after a comma", () => {
    expect(parsePastedContacts("9876543210, Priya\n+91 98111 22233, Ravi Kumar\n9845012345")).toEqual([
      { phone: "9876543210", name: "Priya" },
      { phone: "+91 98111 22233", name: "Ravi Kumar" },
      { phone: "9845012345" },
    ]);
  });
  it("treats several numbers on one line as several people", () => {
    expect(parsePastedContacts("9876543210, 9811122233")).toEqual([{ phone: "9876543210" }, { phone: "9811122233" }]);
  });
  it("skips blank lines and names with no number", () => {
    expect(parsePastedContacts("\n  \nPriya\n9876543210\n")).toEqual([{ phone: "9876543210" }]);
  });
  it("cuts a very long name to 200 characters, so one pasted note cannot sink the whole list", () => {
    expect(parsePastedContacts(`9876543210, ${"x".repeat(300)}`)[0].name).toHaveLength(200);
  });
  it("returns nothing for empty text", () => {
    expect(parsePastedContacts("")).toEqual([]);
  });
});

describe("looksLikePhone", () => {
  it("accepts numbers written the usual ways", () => {
    for (const n of ["9876543210", "+91 98765 43210", "098765-43210", "(044) 2345 6789"]) expect(looksLikePhone(n)).toBe(true);
  });
  it("rejects names and short or mixed text", () => {
    for (const n of ["Priya", "Ravi Kumar", "12", "Flat 4B", "abc9876543210"]) expect(looksLikePhone(n)).toBe(false);
  });
});

describe("calling hours sentence", () => {
  it("names the hours, says any time, or falls back without brackets", () => {
    expect(callingHoursSentence("10 am to 6 pm", "go_out")).toBe("Calls go out only from 10 am to 6 pm.");
    expect(callingHoursSentence("10 am to 6 pm", "start")).toBe("Calls can start only from 10 am to 6 pm.");
    expect(callingHoursSentence("any time", "go_out")).toBe("Calls can go out at any time.");
    expect(callingHoursSentence("any time", "start")).toBe("Calls can start at any time.");
    expect(callingHoursSentence(null, "go_out")).toBe("Calls go out only during your calling hours.");
    expect(callingHoursSentence(undefined, "start")).toBe("Calls can start only during your calling hours.");
    expect(callingHoursSentence("", "go_out")).not.toContain("(");
  });
});
