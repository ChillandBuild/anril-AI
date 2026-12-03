import type { Metadata } from "next";
import { ShopFrame } from "./_parts/ShopFrame";

// Server wrapper so the personal shop pages carry their own metadata: each link is one customer's,
// so search engines must not index or follow it. The page sets the shop's name as the title once loaded.
export const metadata: Metadata = {
  title: { absolute: "Shop" },
  robots: { index: false, follow: false },
};

export default function ShopLayout({ children }: { children: React.ReactNode }) {
  return <ShopFrame>{children}</ShopFrame>;
}
