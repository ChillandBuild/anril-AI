import { notFound } from "next/navigation";
import { BackendUnreachable } from "@/components/backend-unreachable";
import { requireMemoryLab } from "@/lib/memory-lab/gate";
import { clientsFor, enabled } from "@/lib/memory-lab/live-server";
import { ReleaseBPanel } from "./panel";

export const dynamic = "force-dynamic";

export default async function ReleaseBMemoryLabPage() {
  const viewer = await requireMemoryLab();
  if (!viewer) return <BackendUnreachable />;
  if (viewer.mode === "offline") {
    return <ReleaseBPanel clients={[]} mode="offline" />;
  }
  if (!enabled() || !viewer.userId) notFound();
  return <ReleaseBPanel clients={clientsFor(viewer.userId)} mode="developer" />;
}
