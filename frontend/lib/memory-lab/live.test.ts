import { expect, it, vi, beforeEach, afterEach } from "vitest";
import type { IntegrationEvent } from "./contract";
import { answerVerdict, parsePage } from "./live";
import { events } from "./live-server";
import { ist } from "./time";

const auth = vi.hoisted(() => ({ getUser: vi.fn(), getSession:vi.fn() }));
vi.mock("@/lib/supabase/server", () => ({createDeveloperClient: async () => ({auth})}));
const request = (q="tenant_id=a") => events(new Request("http://localhost/events?"+q));
const header = {contractVersion:"memory-lab-1",tenantId:"a"};
const row = {...header,eventId:"9007199254740993",engine:"ninai",configurationVersion:"unified",stage:"writer",
  outcome:"passed",at:"2026-12-31T18:30:00.000112+00:00",chatSource:"playground",traceId:"a".repeat(32)};
const page = {...header,events:[row],nextCursor:row.eventId,hasMore:false};

beforeEach(() => {
  vi.stubEnv("MEMORY_LAB","developer");
  vi.stubEnv("MEMORY_LAB_LIVE","1");
  vi.stubEnv("MEMORY_LAB_LIVE_TENANTS",'{"dev":{"a":"Client A"}}');
  vi.stubEnv("NEXT_PUBLIC_API_URL","https://example.test");
  vi.stubGlobal("fetch",vi.fn(async () => Response.json(page)));
  auth.getUser.mockResolvedValue({data:{user:{id:"dev"}}});
  auth.getSession.mockResolvedValue({data:{session:{access_token:"mock",user:{id:"dev"}}}});
});
afterEach(() => {vi.unstubAllEnvs();vi.unstubAllGlobals();});
it("uses fixed IST across year rollover and rejects missing timestamps", () => {
  expect(ist(row.at)).toBe("01/01/2027, 00:00:00 IST");
  for(const x of [null,undefined,"","invalid","2026-12-01T12:00:00"]) expect(ist(x)).toBeNull();
});
it("keeps large cursors exact, deduplicates and refuses replay", () => {
  expect(parsePage({...page,events:[row,row]},"a","0",2)).toEqual(page);
  expect(parsePage(page,"a",row.eventId,2)).toBeNull();
});
it.each(["correct", "incorrect", "inconclusive"])("accepts verdict %s on a final reply", verdict => {
  const replyPage = {...page, events:[{...row, stage:"final_reply", verdict}]};
  expect(parsePage(replyPage, "a", "0", 2)).toEqual(replyPage);
});
it("accepts older final replies without a verdict", () => {
  const replyPage = {...page, events:[{...row, stage:"final_reply"}]};
  expect(parsePage(replyPage, "a", "0", 2)).toEqual(replyPage);
});
it("keeps an explicit verdict through the server route", async () => {
  const replyPage = {...page, events:[{...row, stage:"final_reply", verdict:"incorrect"}]};
  vi.mocked(fetch).mockResolvedValueOnce(Response.json(replyPage));
  expect(await (await request()).json()).toEqual(replyPage);
});
it("summarizes answer correctness independently of operation outcomes", () => {
  const reply: IntegrationEvent = {...row, contractVersion:"memory-lab-1", engine:"ninai",
    configurationVersion:"unified", stage:"final_reply", outcome:"passed", chatSource:"playground"};
  const correct: IntegrationEvent = {...reply, verdict:"correct"};
  const incorrect: IntegrationEvent = {...reply, verdict:"incorrect"};
  expect(answerVerdict([{...reply, stage:"writer"}])).toBe("not_evaluated");
  expect(answerVerdict([reply])).toBe("not_evaluated");
  expect(answerVerdict([correct, reply, correct])).toBe("correct");
  expect(answerVerdict([incorrect])).toBe("incorrect");
  expect(answerVerdict([correct, incorrect])).toBe("inconclusive");
  expect(answerVerdict([incorrect, correct])).toBe("inconclusive");
});
it.each([{tenantId:"b"},{traceId:null},{stage:"other"},{messageId:"raw"},{raw:"text"},
  {engine:"mem0_oss"},{configurationVersion:null},{tokens:{input:-1,output:null,cached:null}},
  {verdict:"correct"},{stage:"final_reply",verdict:"passed"},{stage:"final_reply",verdict:null},
  {error:{code:"no_memory",message:"exception"}},{at:"2026-02-30T10:00:00Z"}])("rejects invalid record %j", patch => {
  expect(parsePage({...page,events:[{...row,...patch}]},"a","0",2)).toBeNull();
});
it("requires developer mode, allowlist and a matching verified login", async () => {
  expect((await request("tenant_id=b")).status).toBe(403);
  auth.getSession.mockResolvedValue({data:{session:null}});
  expect((await request()).status).toBe(401);
  vi.stubEnv("MEMORY_LAB","offline");
  expect((await request()).status).toBe(404);
  expect(fetch).not.toHaveBeenCalled();
});
it.each(["limit=201","after=-1","after=9223372036854775808","tenant_id=b","other=x"])("rejects %s", async q => {
  expect((await request("tenant_id=a&"+q)).status).toBe(422);
  expect(fetch).not.toHaveBeenCalled();
});
it("never redirects, caches or exposes an invalid payload",async () => {
  vi.mocked(fetch).mockResolvedValueOnce(Response.json({...page,tenantId:"b"}));
  const res = await request();
  expect(res.status).toBe(502);
  expect(await res.json()).toEqual({});
  expect(fetch).toHaveBeenCalledWith(new URL("https://example.test/api/v1/developer/memory-lab/events?tenant_id=a&after=0&limit=100"),
    expect.objectContaining({cache:"no-store",redirect:"error",headers:{Authorization:"Bearer mock"}}));
});
it.each([401,403,404,422,503,504])("sanitizes status %d",async status => {
  vi.mocked(fetch).mockResolvedValueOnce(new Response("private",{status}));
  const res = await request();
  expect(res.status).toBe(status);
  expect(await res.json()).toEqual({});
});
it("fails closed for malformed configuration and an unsafe origin",async () => {
  vi.stubEnv("NEXT_PUBLIC_API_URL","http://example.test");
  expect((await request()).status).toBe(503);
  vi.stubEnv("MEMORY_LAB_LIVE_TENANTS","invalid");
  expect((await request()).status).toBe(403);
  expect(fetch).not.toHaveBeenCalled();
});
it("handles transport timeouts", async () => {
  vi.mocked(fetch).mockRejectedValueOnce(Object.assign(new Error(),{name:"TimeoutError"}));
  expect((await request()).status).toBe(504);
});
