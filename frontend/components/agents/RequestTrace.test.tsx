import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { RequestTrace } from "./RequestTrace";

describe("Connected request details", () => {
  it("distinguishes unmeasured stages from failed or zero-duration stages", () => {
    const html = renderToStaticMarkup(<RequestTrace data={{ version: 1, outcome: "error",
      failure_code: "model_timeout", stages_ms: { memory_retrieval: 0 }, failed_stages: ["reply_generation"],
      memory: { retrieved_count: 2, supplied_count: 0 }, usage: { calls: 2, calls_with_usage: 1, input_tokens: 45 }
    }} />);
    for (const text of ["Memory retrieval", "0 ms", "Reply generation", "Failed", "model_timeout", "2 retrieved", "0 supplied", "45 input", "1 of 2"]) expect(html).toContain(text);
    expect(html).not.toContain("0 output");
  });
  it("does not infer a failure or a token count for old logs", () => {
    const html = renderToStaticMarkup(<RequestTrace data={null} />);
    expect(html).toContain("No stage details");
    expect(html).not.toContain("Failed");
  });
});
