import { describe, expect, it } from "vite-plus/test";

import { isAgentBlocksResult, resultToBlocks } from "@/contexts/agentChat/wire";

describe("isAgentBlocksResult", () => {
  it("accepts a payload whose blocks each carry a string type", () => {
    expect(
      isAgentBlocksResult({
        blocks: [{ type: "text", content: "Done", chart: null }],
        assessment: null,
      }),
    ).toBe(true);
    expect(isAgentBlocksResult({ blocks: [], assessment: null })).toBe(true);
  });

  it.each([
    ["null", null],
    ["a string", "blocks"],
    ["a payload without blocks", { explanation: "text" }],
    ["blocks that are not an array", { blocks: "text" }],
    ["a block that is not an object", { blocks: ["text"] }],
    ["a null block", { blocks: [null] }],
    ["a block without a type", { blocks: [{ content: "text" }] }],
    ["a block whose type is not a string", { blocks: [{ type: 1 }] }],
  ])("rejects %s", (_label, payload) => {
    expect(isAgentBlocksResult(payload)).toBe(false);
  });
});

describe("resultToBlocks", () => {
  it("returns a blocks payload as it is", () => {
    const payload = {
      blocks: [{ type: "text", content: "Done", chart: null }],
      assessment: "good",
    };

    expect(resultToBlocks(payload)).toBe(payload);
  });

  it("wraps the explanation of a payload without blocks in a text block", () => {
    expect(resultToBlocks({ explanation: "Plain answer" })).toEqual({
      blocks: [{ type: "text", content: "Plain answer", chart: null }],
      assessment: null,
    });
  });

  it("wraps a payload with malformed blocks as JSON text", () => {
    const payload = { blocks: ["not a block"] };

    expect(resultToBlocks(payload)).toEqual({
      blocks: [{ type: "text", content: JSON.stringify(payload), chart: null }],
      assessment: null,
    });
  });
});
