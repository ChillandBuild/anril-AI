import { describe, expect, it } from "vitest";
import { ALL_IN_CHARS, CARD_OVERHEAD, MAX_DO, MAX_WHEN, clipWhen, pasteTotalChars, pasteWarning, parsePaste, previewLine, remainingText, usageText } from "./situationsParse";

describe("parsePaste", () => {
  it("reads two blocks", () => {
    const r = parsePaste(
      "WHEN: Customer asks for a discount\nDO: Offer 5% once, then hand over.\n\nWHEN: Customer asks for a callback\nDO: Ask for a time and hand over.",
    );
    expect(r.cards).toEqual([
      { when: "Customer asks for a discount", do: "Offer 5% once, then hand over." },
      { when: "Customer asks for a callback", do: "Ask for a time and hand over." },
    ]);
    expect(r.problems).toEqual([]);
  });

  it("copes with a messy paste: CRLF, lowercase, bullets, wrapped DO, curly quotes", () => {
    const r = parsePaste(
      "- WHEN: asks about “pooja”\r\n- DO: say it is booked\r\nin advance.\r\n\r\nwhen: angry customer\r\ndo: apologise and hand over\r\n\r\n* **WHEN:** wants a refund\r\n* **DO:** hand over",
    );
    expect(r.problems).toEqual([]);
    expect(r.cards).toEqual([
      { when: 'asks about "pooja"', do: "say it is booked in advance." },
      { when: "angry customer", do: "apologise and hand over" },
      { when: "wants a refund", do: "hand over" },
    ]);
  });

  it("reports a block with no DO as a problem and saves no card for it", () => {
    const r = parsePaste("WHEN: Customer asks for a discount");
    expect(r.cards).toEqual([]);
    expect(r.problems).toHaveLength(1);
    expect(r.problems[0].error).toBe("This block has no DO: line.");
    expect(r.problems[0].block).toBe(1);
  });

  it("reports a WHEN over the limit", () => {
    const r = parsePaste(`WHEN: ${"a".repeat(MAX_WHEN + 1)}\nDO: ok`);
    expect(r.problems[0].error).toBe(`WHEN is ${MAX_WHEN + 1} characters; the most is ${MAX_WHEN}.`);
    const d = parsePaste(`WHEN: ok\nDO: ${"b".repeat(MAX_DO + 1)}`);
    expect(d.problems[0].error).toBe(`DO is ${MAX_DO + 1} characters; the most is ${MAX_DO}.`);
  });

  it("starts a new card when a filled label repeats without a blank line", () => {
    const r = parsePaste("WHEN: a\nDO: b\nWHEN: c\nDO: d");
    expect(r.cards).toEqual([{ when: "a", do: "b" }, { when: "c", do: "d" }]);
  });
});

describe("previewLine", () => {
  it("says nothing before anything is pasted", () => {
    expect(previewLine(parsePaste("  "))).toBe("");
  });

  it("counts cards and problems", () => {
    const blocks = Array.from({ length: 12 }, (_, i) => `WHEN: w${i}\nDO: d${i}`);
    blocks.push("WHEN: only a when");
    expect(previewLine(parsePaste(blocks.join("\n\n")))).toBe("12 cards found, 1 problem");
  });

  it("uses singular and plural", () => {
    expect(previewLine(parsePaste("WHEN: a\nDO: b"))).toBe("1 card found, 0 problems");
  });
});

describe("usageText", () => {
  it("shows the meter while every card still goes in", () => {
    expect(usageText(1840, true)).toBe("1,840 / 2,500 characters — all cards go into every reply");
  });

  it("explains the cut-off once the cards pass the limit", () => {
    expect(usageText(3920, false)).toBe("3,920 characters — the 3 best-matching cards go into each reply");
  });
});

describe("remainingText", () => {
  const text = "WHEN: a\nDO: b\n\nWHEN: only a when\n\nWHEN: c\nDO: d";

  it("keeps only the blocks the server could not save", () => {
    const problems = [{ block: 2, text: "WHEN: only a when", error: "This block has no DO: line." }];
    expect(remainingText(text, problems)).toBe("WHEN: only a when");
  });

  it("finds a block by its WHEN line when the problem has no block number", () => {
    const problems = [{ block: null, text: "WHEN: c\nDO: d", error: "This question is already taught for another business." }];
    expect(remainingText(text, problems)).toBe("WHEN: c\nDO: d");
  });

  it("is empty when nothing failed", () => {
    expect(remainingText(text, [])).toBe("");
  });
});

describe("clipWhen", () => {
  it("leaves a short question alone", () => {
    expect(clipWhen("  Do you  deliver? ")).toBe("Do you deliver?");
  });

  it("cuts a long question to 160 characters at a word boundary", () => {
    const q = `${"delivery ".repeat(40)}now?`;
    const out = clipWhen(q);
    expect(out.length).toBeLessThanOrEqual(MAX_WHEN);
    expect(out.endsWith("delivery")).toBe(true);
  });
});

describe("pasteTotalChars", () => {
  it("counts saved chars plus WHEN + DO + 12 per new card, as the server does", () => {
    const cards = [{ when: "abc", do: "defgh" }, { when: "x", do: "y" }];
    expect(pasteTotalChars(1000, cards)).toBe(1000 + (3 + 5 + CARD_OVERHEAD) + (1 + 1 + CARD_OVERHEAD));
  });

  it("is just the saved total with nothing pasted", () => {
    expect(pasteTotalChars(740, [])).toBe(740);
  });
});

describe("pasteWarning", () => {
  const card = { when: "w".repeat(100), do: "d".repeat(88) }; // 100 + 88 + 12 = 200 chars

  it("is silent when the total lands exactly on 2,500", () => {
    expect(pasteWarning(ALL_IN_CHARS - 200, [card])).toBeNull();
  });

  it("warns with the exact words one character over", () => {
    expect(pasteWarning(ALL_IN_CHARS - 199, [card])).toBe(
      "These cards bring your total to 2,501 characters. Above 2,500, each reply gets only the 3 cards that best match the customer's message.",
    );
  });

  it("is silent while nothing has been pasted", () => {
    expect(pasteWarning(3000, [])).toBeNull();
  });
});
