import { describe, expect, it } from "vitest";
import { docKind } from "./useMessageMedia";

describe("docKind", () => {
  it("names the common office files", () => {
    expect(docKind("application/pdf", "x")).toEqual({ label: "PDF", tone: "red" });
    expect(docKind("", "Fees.docx").label).toBe("Word");
    expect(docKind("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", null).label).toBe("Excel");
    expect(docKind("text/csv", "list.csv").label).toBe("CSV");
    expect(docKind("", "deck.pptx").label).toBe("PowerPoint");
    expect(docKind("application/zip", "photos.zip")).toEqual({ label: "ZIP", tone: "slate" });
    expect(docKind("", "")).toEqual({ label: "FILE", tone: "slate" });
  });
});
