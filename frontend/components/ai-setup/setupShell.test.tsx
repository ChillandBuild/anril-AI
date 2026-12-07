import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { SetupShell } from "./SetupShell";
import { SETUP_TABS_WITH_SHELL } from "./setupTabs";

describe("SetupShell", () => {
  it("renders the Test chat button and its children", () => {
    const html = renderToStaticMarkup(<SetupShell>body-text</SetupShell>);
    expect(html).toContain("Test chat");
    expect(html).toContain("body-text");
  });

  it("puts a page's own toolbar in the same row", () => {
    const html = renderToStaticMarkup(<SetupShell toolbar={<b>my-toolbar</b>}>x</SetupShell>);
    expect(html).toContain("my-toolbar");
  });
});

describe("every Anril Setup tab", () => {
  it("lists the six tabs that use the shell", () => {
    expect(SETUP_TABS_WITH_SHELL).toHaveLength(6);
  });

  it.each(SETUP_TABS_WITH_SHELL)("%s uses SetupShell", (file) => {
    const src = readFileSync(resolve(__dirname, "../..", file), "utf8");
    expect(src).toMatch(/from "@\/components\/ai-setup\/SetupShell"/);
    expect(src).toMatch(/<SetupShell[\s>]/);
  });

  it("no page keeps its own Test chat button", () => {
    for (const file of SETUP_TABS_WITH_SHELL) {
      const src = readFileSync(resolve(__dirname, "../..", file), "utf8");
      expect(src, file).not.toContain("<MessageCircle");
    }
  });
});
