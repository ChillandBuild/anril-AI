import type { Metadata } from "next";

// Each pay link is one customer's: search engines must not index or follow it.
export const metadata: Metadata = {
  title: { absolute: "Pay" },
  robots: { index: false, follow: false },
};

export default function PayLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-[#E9EEEC] text-[#13201C] [color-scheme:light]">
      <div className="mx-auto flex min-h-screen w-full max-w-md flex-col bg-white shadow-[0_0_0_1px_rgba(19,32,28,.04),0_12px_40px_rgba(19,32,28,.08)]">
        {children}
      </div>
    </div>
  );
}
