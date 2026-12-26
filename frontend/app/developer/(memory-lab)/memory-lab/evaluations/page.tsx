import { BackendUnreachable } from "@/components/backend-unreachable";
import { openLab, type SearchParams } from "../open";
import { EvaluationsClient } from "./client";

export default async function EvaluationsPage({ searchParams }: { searchParams: SearchParams }) {
  const view = await openLab(searchParams);
  if (!view) return <BackendUnreachable />;
  // Keyed by client: an opened file and typed notes never carry over to another one.
  return <EvaluationsClient key={view.data.tenant.id} view={view} />;
}
