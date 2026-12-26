import type { Tenant } from "../contract";

export const TENANTS: Tenant[] = [
  { id: "kelir", name: "Kelir", isClient: true, agents: [{ id: "anbu", name: "Anbu companion" }] },
  { id: "astrotamil", name: "AstroTamil", isClient: true, agents: [{ id: "jothidar-ai", name: "Jothidar AI" }] },
  { id: "demo-clinic", name: "Demo clinic (made up)", isClient: true, agents: [{ id: "reception", name: "Reception assistant" }] },
  { id: "shared", name: "Shared engine tests", isClient: false, agents: [] },
];
