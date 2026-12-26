import Link from "next/link";
import { enabled } from "@/lib/memory-lab/live-server";
import type { Metadata } from "next";
import { BackendUnreachable } from "@/components/backend-unreachable";
import { requireMemoryLab } from "@/lib/memory-lab/gate";
import { DeveloperSidebar } from "../../(console)/sidebar";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Memory Lab", robots: { index: false, follow: false } };

export default async function MemoryLabLayout({ children }: { children: React.ReactNode }) {
  const viewer = await requireMemoryLab();
  if (!viewer) return <BackendUnreachable />;
  return (
    <div className="min-h-screen bg-background lg:flex">
      <DeveloperSidebar userEmail={viewer.email} memoryLab offline={viewer.mode === "offline"} />
      <main className="min-w-0 flex-1">
        {viewer.mode === "developer" && enabled() && <nav aria-label="Memory Lab views" className="flex gap-6 border-b border-border bg-white px-6 py-3 text-sm font-medium text-primary">
          <Link href="/developer/memory-lab">Saved evaluations</Link>
          <Link href="/developer/memory-lab/live" prefetch={false}>Live events</Link>
          <Link href="/developer/memory-lab/release-b" prefetch={false}>Memory Lab v2</Link>
        </nav>}
        {children}
      </main>
    </div>
  );
}
