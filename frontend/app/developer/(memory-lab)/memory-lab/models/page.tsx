import { BackendUnreachable } from "@/components/backend-unreachable";
import { openLab, type SearchParams } from "../open";
import { ModelsClient } from "./client";

export default async function ModelsPage({ searchParams }: { searchParams: SearchParams }) {
  const view = await openLab(searchParams, { compare: true });
  if (!view) return <BackendUnreachable />;
  return <ModelsClient view={view} />;
}
