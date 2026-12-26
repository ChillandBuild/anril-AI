import type { Metadata } from "next";

// A throwaway page to try each way back to WhatsApp on a real phone. Not for customers.
export const metadata: Metadata = {
  title: { absolute: "Back test" },
  robots: { index: false, follow: false },
};

export default function BackTestLayout({ children }: { children: React.ReactNode }) {
  return <div className="mx-auto min-h-screen max-w-md bg-white p-5 text-[#13201C] [color-scheme:light]">{children}</div>;
}
