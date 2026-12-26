import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/supabase/client", () => ({
  createClient: () => ({ auth: { getSession: async () => ({ data: { session: null } }) } }),
}));

import { companionsApi } from "@/lib/api";

afterEach(() => vi.unstubAllGlobals());

describe("creating an agent", () => {
  it("sends the three picks", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(new Response("{}", { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    const body = { name: "Meera", memory_engine_id: "mem0_oss", reply_model_id: "r", memory_writer_model_id: "w" };
    await companionsApi.create(body);
    expect(JSON.parse(fetchMock.mock.calls[0][1]!.body as string)).toEqual(body);
  });

  it("hands a refusal's detail object to the screen", async () => {
    const detail = { code: "memory_writer_not_allowed", message: "m", allowed_writers: [{ model_id: "w", display_name: "W" }] };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail }), { status: 422 })));
    await expect(companionsApi.create({ name: "Meera" })).rejects.toMatchObject({ status: 422, detail });
  });
});
