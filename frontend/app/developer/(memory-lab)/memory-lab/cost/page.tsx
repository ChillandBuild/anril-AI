import { BackendUnreachable } from "@/components/backend-unreachable";
import { openLab, type SearchParams } from "../open";
import { CostClient } from "./client";

export default async function Page({ searchParams }: { searchParams: SearchParams }) {
  const view = await openLab(searchParams);
  if (!view) return <BackendUnreachable />;
  return <CostClient view={view} />;
}
