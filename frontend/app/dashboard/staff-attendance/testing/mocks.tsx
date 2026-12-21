/* What the screen tests put in place of the router, links, the dropdown, toasts and the server. Each test file points
 * vi.mock at these. Nothing of the app is imported here, so a mock never loads the module it replaces. */
import { vi } from "vitest";
import { useSyncExternalStore, type ReactNode } from "react";

const watching = new Set<() => void>();
const watch = (changed: () => void) => {
  watching.add(changed);
  return () => watching.delete(changed);
};

/** The address. A test sets `query` before it draws a screen; the screen's replace() changes it and draws again, as Next does. */
export const nav = {
  pathname: "/dashboard/staff-attendance",
  query: "",
  replace: vi.fn((address: string) => {
    nav.query = address.split("?")[1] ?? "";
    watching.forEach((changed) => changed());
  }),
  push: vi.fn(),
};

let seen = { query: "", params: new URLSearchParams() };
const params = () => {
  if (seen.query !== nav.query) seen = { query: nav.query, params: new URLSearchParams(nav.query) };
  return seen.params;
};

export const navigation = {
  useSearchParams: () => useSyncExternalStore(watch, params),
  usePathname: () => nav.pathname,
  useRouter: () => ({ replace: nav.replace, push: nav.push }),
};

export const link = {
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} {...rest}>{children}</a>,
};

/** The page's Select is a Radix menu that needs a real browser; a native select takes the same props. */
export const select = {
  Select: ({ value, onChange, options, disabled, "aria-label": label }: {
    value: string; onChange: (v: string) => void; options: { value: string; text?: string; label: ReactNode }[]; disabled?: boolean;
    "aria-label"?: string;
  }) => (
    <select aria-label={label} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)}>
      {options.map((o) => <option key={o.value} value={o.value}>{typeof o.label === "string" || !o.text ? o.label : o.text}</option>)}
    </select>
  ),
};

export const sonner = { toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } };

/** @/lib/staffAttendance: its constant as it is there (loading the real module would load Supabase), and the server calls. */
export const api = {
  ALL_OFFICES: "all",
  attendance: {
    me: vi.fn(), page: vi.fn(), act: vi.fn(), download: vi.fn(), upload: vi.fn(), confirmImport: vi.fn(), driveConnect: vi.fn(),
    selfie: vi.fn(async () => "blob:selfie"),
  },
};
