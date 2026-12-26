import { expect, it } from "vitest";
import { csvFormat } from "./adapters/csv";
import { NOT_RECORDED, filterCases, parseFilters } from "./eval-filter";
import { loadLab, tenantRuns } from "./load";

const casesOf = (tenant: string, dataset: string) => {
  const ids = tenantRuns(tenant).filter((r) => r.dataset === dataset).map((r) => r.id);
  return loadLab(tenant, ids).cases;
};
const everyCase = () => ["kelir", "astrotamil"].flatMap((t) => loadLab(t, tenantRuns(t).map((r) => r.id)).cases);

it("the older checks say they came from the playground", () => {
  const cases = [...casesOf("kelir", "Older 51 checks"), ...casesOf("astrotamil", "Older 51 checks")];
  expect(cases).toHaveLength(51);
  expect(new Set(cases.map((c) => c.chatSource))).toEqual(new Set(["playground"]));
});

it("nothing bundled claims to come from the connected API", () => {
  const sources = everyCase().map((c) => c.chatSource);
  expect(sources.length).toBeGreaterThan(51);
  expect(sources).not.toContain("connected_api");
  expect(sources).toContain("test_set");
});

const HEADER = "case_id,story,business,agent,dataset,dataset_source,language,target_client,final_pass,ungraded,reason_summary,"
  + "first_failure_stage,downstream_failures,leak_flags,leak_unknown,input_tokens,output_tokens,cost_inr,calls,latency_ms,"
  + "extraction,validation,storage,retrieval,prompt,first_draft,delivery";
const row = (id: string, source: string) => `${id},,,anbu,anbu_real,${source},en,kelir,true,false,,,,,,,,,,,pass,pass,pass,pass,pass,pass,pass`;
const read = (...rows: string[]) =>
  csvFormat.parse([HEADER, ...rows].join("\n"), { fileName: "x.csv", path: "x.csv", sha256: null, kind: "local_import" }).cases;

it("keeps playground, connected API and unrecorded chats apart, and filters on each", () => {
  const cases = read(row("a", "historical_playground"), row("b", "connected_api"), row("c", ""));
  expect(cases.map((c) => c.chatSource)).toEqual(["playground", "connected_api", null]);
  const pick = (chatSource: string) => filterCases(cases, parseFilters({ chatSource }, cases, []), []).map((c) => c.title);
  expect([pick("playground"), pick("connected_api"), pick(NOT_RECORDED), pick("junk")]).toEqual([["a"], ["b"], ["c"], ["a", "b", "c"]]);
});

it("refuses a source it does not know instead of guessing", () => {
  expect(() => read(row("a", "whatsapp"))).toThrow(/dataset_source/);
});
