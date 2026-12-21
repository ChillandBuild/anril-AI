import type { Metadata } from "next";

// Each staff member's own page, opened from WhatsApp. next.config.mjs also sends the headers that keep the address (their key)
// away from other sites and search engines. The page sets its own title once it knows the person's language.
export const metadata: Metadata = {
  title: { absolute: "Attendance" },
  description: null,
  keywords: null,
  openGraph: { title: "Attendance", images: [] },
  twitter: { card: "summary", title: "Attendance", images: [] },
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

export default function AttendanceLayout({ children }: { children: React.ReactNode }) {
  return children;
}
