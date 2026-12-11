import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CallingOverviewCard } from "./CallingOverviewCard";

const swrData: Record<string, unknown> = {};

vi.mock("swr", () => ({
  default: (key: string) => ({ data: swrData[key], error: undefined, isLoading: false }),
}));
vi.mock("@/lib/connectionsApi", () => ({ connectionsApi: { calling: vi.fn() } }));
vi.mock("@/lib/callRulesApi", () => ({ callRulesApi: { rules: vi.fn() } }));
vi.mock("@/lib/api", () => ({ api: { settings: { getTelecallingConfig: vi.fn() } } }));

const CALLING = {
  available: true,
  provider: "sim",
  people: [],
  rules: { daily_target_calls: 50, calling_hours: "9 am to 6 pm" },
};
const LINE = "Auto-assign is off: callers get only leads you give them.";

describe("CallingOverviewCard auto-assign line", () => {
  beforeEach(() => {
    swrData["connections:calling"] = CALLING;
  });

  it("shows one line with a Turn on link to the assignment section when auto-assign is off", () => {
    swrData["telecalling:config"] = { enabled: false };
    const html = renderToStaticMarkup(<CallingOverviewCard />);
    expect(html).toContain(LINE);
    expect(html).toMatch(/<a [^>]*href="#telecalling-assignment"[^>]*>Turn on<\/a>/);
  });

  it("shows nothing when auto-assign is on", () => {
    swrData["telecalling:config"] = { enabled: true };
    const html = renderToStaticMarkup(<CallingOverviewCard />);
    expect(html).not.toContain(LINE);
    expect(html).not.toContain("Turn on");
  });

  it("shows nothing while the config has not loaded", () => {
    swrData["telecalling:config"] = undefined;
    expect(renderToStaticMarkup(<CallingOverviewCard />)).not.toContain(LINE);
  });
});
