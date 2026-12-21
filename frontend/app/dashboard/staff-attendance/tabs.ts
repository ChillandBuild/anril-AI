/** The screens, in the order of the tab row. `needs`: the right it takes (backend access.py). */
export const TABS: { path: string; label: string; needs: string }[] = [
  { path: "", label: "Today", needs: "view" },
  { path: "/calendar", label: "Calendar", needs: "view" },
  { path: "/reports", label: "Reports", needs: "view" },
  { path: "/staff", label: "Staff & shifts", needs: "view" },
  { path: "/roster", label: "Roster", needs: "roster" },
  { path: "/leave", label: "Leave & requests", needs: "leave" },
  { path: "/salary", label: "Salary", needs: "salary" },
  { path: "/offices", label: "Offices", needs: "offices" },
  { path: "/users", label: "Logins", needs: "users" },
  { path: "/features", label: "Features", needs: "features" },
  { path: "/settings", label: "Settings", needs: "settings" },
  { path: "/log", label: "Change log", needs: "log" },
];

export const ROOT = "/dashboard/staff-attendance";

export const tabsFor = (can: string[]) => TABS.filter((t) => can.includes(t.needs));

/** Pages that stand alone: opened from a link in WhatsApp, an Excel file or Google. */
export const isBare = (pathname: string) => /^\/dashboard\/staff-attendance\/(selfie|drive)(\/|$)/.test(pathname);
