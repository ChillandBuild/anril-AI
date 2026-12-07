import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { Metric, PeopleActions, ReportActions, peopleActionsFor, periodLabel, updatedLabel, whatsAppShareHref, type PeopleActionRights } from "./reportsUi";
import type { NavAccess } from "@/components/nav/navSections";
import { OverviewTab, TargetBar } from "./OverviewTab";

vi.mock("@/app/dashboard/contexts/AuthRoleContext", () => ({
  useAuthRole: () => ({ role: "agent", permissions: [] }),
}));

describe("Metric", () => {
  it("a people number is a button with a plain label", () => {
    const html = renderToStaticMarkup(<Metric label="New chats" value={42} people={{ metric: "new_chats" }} onPeople={() => {}} />);
    expect(html).toContain("<button");
    expect(html).toContain("Show the people");
  });
  it("a zero is not a button", () => {
    const html = renderToStaticMarkup(<Metric label="New chats" value={0} people={{ metric: "new_chats" }} onPeople={() => {}} />);
    expect(html).not.toContain("<button");
  });
  it("shows rupees and the before figure with a good-news arrow", () => {
    const html = renderToStaticMarkup(<Metric label="Sales" statKey="sales_paise" kind="paise" value={1840000} before={1000000} />);
    expect(html).toContain("₹18,400");
    expect(html).toContain("before: ₹10,000");
    expect(html).toContain("text-emerald-700");
  });
  it("a rise in cost is shown as bad news", () => {
    const html = renderToStaticMarkup(<Metric label="Cost per chat" statKey="cost_per_chat_paise" kind="paise" value={5000} before={4000} />);
    expect(html).toContain("text-red-700");
  });
});

describe("TargetBar", () => {
  it("shows rupees and a percent", () => {
    const html = renderToStaticMarkup(<TargetBar target={{ this_month: { month: "2026-11", target_paise: 20000000, money_in_paise: 18600000, pct: 93 } }} />);
    expect(html).toContain("₹1,86,000 of ₹2,00,000");
    expect(html).toContain("93%");
  });
  it("without money, only the percent", () => {
    const html = renderToStaticMarkup(<TargetBar target={{ this_month: { month: "2026-11", target_paise: 20000000, money_in_paise: null, pct: 93 } }} />);
    expect(html).not.toContain("₹");
    expect(html).toContain("of the target");
  });
  it("shows the profit estimate under the target for people who may see profit", () => {
    const html = renderToStaticMarkup(<TargetBar target={{ this_month: { month: "2026-11", target_paise: 20000000, money_in_paise: 18600000, pct: 93 }, profit_this_month: { profit_paise: 4250000, month: "2026-11" } }} />);
    expect(html).toContain("Target &amp; profit");
    expect(html).toContain("Estimated profit so far");
    expect(html).toContain("₹42,500");
  });
  it("profit alone still shows when no target is set; nothing at all without either", () => {
    const html = renderToStaticMarkup(<TargetBar target={{ this_month: { month: "2026-11" }, profit_this_month: { profit_paise: -50000, month: "2026-11" } }} />);
    expect(html).toContain("Estimated profit so far");
    expect(html).not.toContain("progressbar");
    expect(renderToStaticMarkup(<TargetBar target={{ this_month: { month: "2026-11" } }} />)).toBe("");
  });
  it("no profit line without the profit figure", () => {
    const html = renderToStaticMarkup(<TargetBar target={{ this_month: { month: "2026-11", target_paise: 20000000, money_in_paise: 1, pct: 1 } }} />);
    expect(html).not.toContain("Estimated profit");
    expect(html).toContain("Target for");
  });
  it("no target, no bar", () => {
    expect(renderToStaticMarkup(<TargetBar target={null} />)).toBe("");
  });
});

describe("Reports Overview while loading", () => {
  it("shows exactly one loader, not one for the report and one for the comparison", () => {
    const html = renderToStaticMarkup(
      <OverviewTab
        query="preset=last_7d"
        range={{ preset: "last_7d", start: "", end: "" }}
        comparison={{ mode: "previous", start: "", end: "" }}
        onMoneyHidden={() => {}}
      />,
    );
    expect(html.match(/aria-label="Loading"/g)?.length).toBe(1);
  });
});

describe("share and freshness", () => {
  it("whatsAppShareHref encodes rupee, ampersand and newlines", () => {
    const href = whatsAppShareHref("Sales ₹5 & more\nline2");
    expect(href.startsWith("https://wa.me/?text=")).toBe(true);
    expect(href).toContain(encodeURIComponent("₹"));
    expect(href).toContain("%26");
    expect(href).toContain("%0A");
  });
  it("updatedLabel steps through minutes and hours", () => {
    const t = 1_000_000;
    expect(updatedLabel(t, t)).toBe("Updated just now");
    expect(updatedLabel(t, t + 59_000)).toBe("Updated just now");
    expect(updatedLabel(t, t + 60_000)).toBe("Updated 1 min ago");
    expect(updatedLabel(t, t + 59 * 60_000)).toBe("Updated 59 min ago");
    expect(updatedLabel(t, t + 120 * 60_000)).toBe("Updated 2 hr ago");
  });
  it("ReportActions shows the share link only with text", () => {
    const none = renderToStaticMarkup(<ReportActions onReload={() => {}} />);
    expect(none).not.toContain("wa.me");
    const some = renderToStaticMarkup(<ReportActions onReload={() => {}} shareText="Money · x: y" />);
    expect(some).toContain("wa.me");
    expect(some).toContain("noopener noreferrer");
  });
});

describe("periodLabel", () => {
  it("uses short human dates", () => {
    expect(periodLabel("from=2026-11-01&to=2026-11-29")).toBe("1 Nov – 29 Nov");
    expect(periodLabel("from=2026-11-05&to=2026-11-05")).toBe("5 Nov");
    expect(periodLabel("range=7d")).toBe("this period");
  });
});

describe("people sheet actions", () => {
  const accessFor = (role: string, permissions: string[], outboundOn = true): NavAccess => ({
    isSubscribed: true, messagingOn: true, inboundOn: true, outboundOn, smsOn: false, canServices: false,
    canSettings: false, brainGate: false, telecallingVisible: false, telecallingPages: [],
    can: (p) => role === "owner" || permissions.includes(p),
    canAny: (ps) => role === "owner" || ps.some((p) => permissions.includes(p)),
  });
  const noop = () => {};
  const render = (rights: PeopleActionRights, count = 3) => renderToStaticMarkup(
    <PeopleActions rights={rights} count={count} busy={false} defaultName="Picked" onMessageAll={noop} onSaveGroup={async () => true} onExcel={noop} />,
  );

  it("the owner gets all three", () => {
    expect(peopleActionsFor(accessFor("owner", []))).toEqual({ messageAll: true, saveGroup: true, excel: true });
  });
  it("Message all needs leads.manage and Reach on the menu", () => {
    const reach = ["leads.manage", "outbound_leads.view"];
    expect(peopleActionsFor(accessFor("staff", reach)).messageAll).toBe(true);
    expect(peopleActionsFor(accessFor("staff", ["leads.manage"])).messageAll).toBe(false);
    expect(peopleActionsFor(accessFor("staff", reach, false)).messageAll).toBe(false);
    expect(peopleActionsFor(accessFor("staff", ["outbound_leads.view"])).messageAll).toBe(false);
  });
  it("Save as group needs leads.manage; Excel needs analytics.view and leads.download", () => {
    expect(peopleActionsFor(accessFor("staff", ["leads.manage"])).saveGroup).toBe(true);
    expect(peopleActionsFor(accessFor("staff", ["leads.view"])).saveGroup).toBe(false);
    expect(peopleActionsFor(accessFor("staff", ["analytics.view", "leads.download"])).excel).toBe(true);
    expect(peopleActionsFor(accessFor("staff", ["analytics.view"])).excel).toBe(false);
    expect(peopleActionsFor(accessFor("caller", ["analytics.view", "leads.view"]))).toEqual({ messageAll: false, saveGroup: false, excel: false });
  });
  it("shows only the buttons the login may use", () => {
    const all = render({ messageAll: true, saveGroup: true, excel: true });
    expect(all).toContain("Message all");
    expect(all).toContain("Save as group");
    expect(all).toContain("Excel");
    const excelOnly = render({ messageAll: false, saveGroup: false, excel: true });
    expect(excelOnly).not.toContain("Message all");
    expect(excelOnly).not.toContain("Save as group");
    expect(excelOnly).toContain("Excel");
  });
  it("nothing at all with no rights or an empty list", () => {
    expect(render({ messageAll: false, saveGroup: false, excel: false })).toBe("");
    expect(render({ messageAll: true, saveGroup: true, excel: true }, 0)).toBe("");
  });
});
