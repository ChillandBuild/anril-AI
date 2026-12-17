"use client";
import { usePathname } from "next/navigation";
import { SettingsFormProvider } from "./SettingsFormContext";

/** These skip the settings form provider, which shows only "Change password" to people without settings.view:
 * text size is open to everyone (it only changes their own screen), and Anril in WhatsApp has its own permission
 * (the backend checks it; the page shows its answer). */
const OWN_GATE = ["/dashboard/settings/display", "/dashboard/settings/owner-whatsapp"];
/** Your account (profile, password, passkeys) is for every teammate; it still needs the provider for the profile. */
const YOUR_ACCOUNT = "/dashboard/settings/your-account";

const under = (pathname: string, page: string) => pathname === page || pathname.startsWith(`${page}/`);

export default function SettingsLayout({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() ?? "";
  if (OWN_GATE.some((page) => under(pathname, page))) return <>{children}</>;
  const openToAll = under(pathname, YOUR_ACCOUNT);
  return <SettingsFormProvider openToAll={openToAll}>{children}</SettingsFormProvider>;
}
