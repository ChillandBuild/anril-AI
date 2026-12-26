import { notFound } from "next/navigation";
import { BackendUnreachable } from "@/components/backend-unreachable";
import { requireMemoryLab } from "@/lib/memory-lab/gate";
import { clientsFor, enabled } from "@/lib/memory-lab/live-server";
import { LiveFeed } from "./feed";

export default async function LivePage() {
  const viewer = await requireMemoryLab();
  if (!viewer) return <BackendUnreachable />;
  if (!enabled() || viewer.mode !== "developer" || !viewer.userId) notFound();
  return <LiveFeed clients={clientsFor(viewer.userId)} />;
}
