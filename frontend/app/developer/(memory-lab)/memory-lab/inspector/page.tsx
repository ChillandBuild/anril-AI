import { BackendUnreachable } from "@/components/backend-unreachable";
import { openLab, type SearchParams } from "../open";
import { InspectorClient } from "./client";

export default async function InspectorPage({ searchParams }: { searchParams: SearchParams }) {
  const view = await openLab(searchParams);
  if (!view) return <BackendUnreachable />;
  return <InspectorClient view={view} />;
}
