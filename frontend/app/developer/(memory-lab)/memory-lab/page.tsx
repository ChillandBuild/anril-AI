import { BackendUnreachable } from "@/components/backend-unreachable";
import { openLab, type SearchParams } from "./open";
import { OverviewClient } from "./overview";

export default async function OverviewPage({ searchParams }: { searchParams: SearchParams }) {
  const view = await openLab(searchParams);
  if (!view) return <BackendUnreachable />;
  return <OverviewClient view={view} />;
}
