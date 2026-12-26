import { BackendUnreachable } from "@/components/backend-unreachable";
import { openLab, type SearchParams } from "../open";
import { EnginesClient } from "./client";

export default async function EnginesPage({ searchParams }: { searchParams: SearchParams }) {
  const view = await openLab(searchParams, { compare: true });
  if (!view) return <BackendUnreachable />;
  return <EnginesClient view={view} />;
}
