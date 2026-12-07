import { describe, expect, it } from "vitest";
import { campaignFileName, combineSources, consentKind, differentNumbers, listVariableProblem, phoneKey, selectedLine } from "./reachSources";

describe("combineSources", () => {
  it("keeps each list's optIn on its rows", () => {
    const { leads, counts } = combineSources([
      { kind: "group", label: "Bought in 90 days", rows: [], optIn: null, count: 142 },
      { kind: "notebook", label: "Notebook scan", rows: [{ phone: "9876543210", name: "Priya" }], optIn: "offline_event" },
      { kind: "file", label: "diwali.csv", rows: [{ phone: "9876543210", extra_cols: { phone: "9876543210" } }, { phone: "9811122233" }], optIn: "website_form" },
    ]);
    expect(leads).toEqual([
      { phone: "9876543210", name: "Priya", opt_in_source: "offline_event", extra_cols: {} },
      { phone: "9876543210", name: undefined, opt_in_source: "website_form", extra_cols: { phone: "9876543210" } },
      { phone: "9811122233", name: undefined, opt_in_source: "website_form", extra_cols: {} },
    ]);
    expect(counts).toEqual({ group: 142, notebook: 1, file: 2 });
  });

  it("never sends a group's people from the browser and drops rows with no phone", () => {
    const { leads } = combineSources([
      { kind: "group", label: "G", rows: [{ phone: "9876543210" }], optIn: null, count: 1 },
      { kind: "file", label: "f.csv", rows: [{ phone: "" }], optIn: "website_form" },
    ]);
    expect(leads).toEqual([]);
  });
});

describe("selectedLine", () => {
  it("adds up all three sources", () => {
    expect(selectedLine({ group: 142, notebook: 286, file: 572 }))
      .toBe("Selected: 142 from group + 286 from notebook + 572 from file = 1,000 people. Repeats are removed in Step 3.");
  });
  it("leaves out sources with nobody", () => {
    expect(selectedLine({ group: 0, notebook: 0, file: 572 }))
      .toBe("Selected: 572 from file = 572 people. Repeats are removed in Step 3.");
  });
  it("says when nothing is picked", () => {
    expect(selectedLine({ group: 0, notebook: 0, file: 0 })).toBe("Nobody selected yet. Pick a group, scan a notebook or upload a file.");
  });
});

describe("campaignFileName", () => {
  it("keeps the file's own name when there is no notebook", () => {
    expect(campaignFileName("diwali.csv", 0)).toBe("diwali.csv");
    expect(campaignFileName(null, 0)).toBeNull();
  });
  it("names the notebook with or without a file", () => {
    expect(campaignFileName("diwali.csv", 286)).toBe("diwali.csv + notebook (286)");
    expect(campaignFileName(null, 286)).toBe("Notebook scan (286)");
  });
});

describe("consentKind", () => {
  it("matches the server's table", () => {
    expect(consentKind("website_form")).toBe("marketing");
    expect(consentKind("previous_enquiry")).toBe("utility");
    expect(consentKind("offline_event")).toBe("utility");
    expect(consentKind("manual")).toBe("blocked");
    expect(consentKind("")).toBe("blocked");
  });
});

describe("phoneKey / differentNumbers", () => {
  // Mirrors the server's send key (routes/upload.py _normalize_phone), so Step 3 counts what is really sent.
  it("reads one person in any spelling", () => {
    expect(phoneKey("+91 98765 43210")).toBe("+919876543210");
    expect(phoneKey("09876543210")).toBe("+919876543210");
    expect(phoneKey("919876543210")).toBe("+919876543210");
    expect(phoneKey("98765 43210 (mob)")).toBe("+919876543210");
    expect(phoneKey("+44 20 7946 0958")).toBe("+442079460958");
    expect(phoneKey("abc")).toBeNull();
    expect(phoneKey("12345")).toBeNull();
    expect(differentNumbers([{ phone: "9876543210" }, { phone: "+919876543210" }, { phone: "9811122233" }, { phone: "" }])).toBe(2);
  });
  it("counts a number with words beside it as the same person, like the server", () => {
    expect(differentNumbers([{ phone: "98765 43210 (mob)" }, { phone: "+91 98765 43210" }, { phone: "98765-43210 office" }])).toBe(1);
  });
});

describe("listVariableProblem", () => {
  const nb = ["Name", "Phone", "name", "phone"];
  it("flags a file-only column for notebook people", () => {
    expect(listVariableProblem(["name", "course"], nb, "name", "notebook"))
      .toBe('Notebook people have no "course". Map {{2}} to name or leave it empty.');
  });
  it("is fine with name, phone or nothing mapped", () => {
    expect(listVariableProblem(["name", "", "phone"], nb, "name", "notebook")).toBeNull();
    expect(listVariableProblem([], nb, "Name", "notebook")).toBeNull();
  });
  it("blocks a file-only column for a group beside a file (group people have only Name and Phone)", () => {
    expect(listVariableProblem(["Name", "course"], ["Name", "Phone"], "Name", "group", ["Name"]))
      .toBe('People from your group have no "course". Map {{2}} to Name or leave it empty.');
    expect(listVariableProblem(["Name", "", "Phone"], ["Name", "Phone"], "Name", "group")).toBeNull();
  });
  it("lets {{1}} use the file's name column for a group (it falls back to their name), but not later slots", () => {
    expect(listVariableProblem(["Student Name"], ["Name", "Phone"], null, "group", ["Student Name"])).toBeNull();
    expect(listVariableProblem(["", "Student Name"], ["Name", "Phone"], null, "group", ["Student Name"]))
      .toBe('People from your group have no "Student Name". Leave {{2}} empty.');
  });
});
