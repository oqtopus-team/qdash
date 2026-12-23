import { describe, expect, it } from "vite-plus/test";

import { isAgentBlocksResult, resultToBlocks } from "@/contexts/agentChat/wire";

// Entries are not inspected, matching the server transcript's `_result_blocks`.
const unvalidatedBlocks: [string, unknown[]][] = [
  ["no blocks", []],
  ["a block with a string type", [{ type: "text", content: "Done", chart: null }]],
  ["a non-object block", ["text"]],
  ["a null block", [null]],
  ["a block without a type", [{ content: "text" }]],
  ["a block whose type is not a string", [{ type: 1 }]],
];

describe("isAgentBlocksResult", () => {
  it.each(unvalidatedBlocks)("accepts a blocks array with %s", (_label, blocks) => {
    expect(isAgentBlocksResult({ blocks, assessment: null })).toBe(true);
  });

  it.each([
    ["null", null],
    ["a string", "blocks"],
    ["a payload without blocks", { explanation: "text" }],
    ["blocks that are not an array", { blocks: "text" }],
  ])("rejects %s", (_label, payload) => {
    expect(isAgentBlocksResult(payload)).toBe(false);
  });
});

describe("resultToBlocks", () => {
  it.each(unvalidatedBlocks)("returns a payload with %s as it is", (_label, blocks) => {
    const payload = { blocks, assessment: "good" };

    expect(resultToBlocks(payload)).toBe(payload);
  });

  it("wraps the explanation of a payload without blocks in a text block", () => {
    expect(resultToBlocks({ explanation: "Plain answer" })).toEqual({
      blocks: [{ type: "text", content: "Plain answer", chart: null }],
      assessment: null,
    });
  });

  it("wraps a payload whose blocks are not an array as JSON text", () => {
    const payload = { blocks: "not blocks" };

    expect(resultToBlocks(payload)).toEqual({
      blocks: [{ type: "text", content: JSON.stringify(payload), chart: null }],
      assessment: null,
    });
  });
});
