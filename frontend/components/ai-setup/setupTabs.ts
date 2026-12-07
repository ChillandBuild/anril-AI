/** The Anril Setup tabs (NavSection "aiSetup" in components/nav/navSections.ts) that wrap their body in SetupShell, as page
 * files under frontend/. The Brain overview page is not here: its own BrainHeader carries the AI switch, Refresh and
 * Undo, and its Test tab is the test chat. */
export const SETUP_TABS_WITH_SHELL: string[] = [
  "app/dashboard/brain/couldnt-answer/page.tsx",
  "app/dashboard/brain/report-card/page.tsx",
  "app/dashboard/brain/scoring/page.tsx",
  "app/dashboard/knowledge/page.tsx",
  "app/dashboard/teach/page.tsx",
  "app/dashboard/settings/auto-reply/page.tsx",
];
