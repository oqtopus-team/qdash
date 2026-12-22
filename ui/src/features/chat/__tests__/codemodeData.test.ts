import { describe, expect, it } from "vite-plus/test";

import type { TraceStep } from "@/types/agentChat";
import {
  callLabel,
  codemodeData,
  codemodeFailure,
  splitCodemodeOutput,
} from "@/features/chat/codemodeData";

type ToolStep = Extract<TraceStep, { kind: "tool" }>;

const script = (fields: Partial<ToolStep>): ToolStep => ({
  kind: "tool",
  id: "s1",
  tool: "codemode",
  label: "Code mode script",
  status: "done",
  startedAt: 0,
  endedAt: 1000,
  args: { code: "text(1)" },
  ...fields,
});

const FOOTER =
  "Tool calls: 2, 1 failed\ndone      qdash_list_chips (12 ms)\nerror     qdash_get_qubit (40 ms): QDash answered 503: retry later";

describe("codemodeData", () => {
  it("prefers the structured calls and keeps only the printed text as output", () => {
    const data = codemodeData(
      script({
        status: "error",
        output: `mean 5.01\nstd 0.2\n\n${FOOTER}`,
        codemodeCalls: [
          { name: "qdash_list_chips", status: "done", durationMs: 12 },
          { name: "qdash_get_qubit", status: "error", durationMs: 40, error: "QDash answered 503" },
        ],
      }),
    );
    expect(data).toEqual({
      script: "text(1)",
      output: "mean 5.01\nstd 0.2",
      calls: [
        { name: "qdash_list_chips", status: "done", durationMs: 12 },
        { name: "qdash_get_qubit", status: "error", durationMs: 40, error: "QDash answered 503" },
      ],
      total: 2,
      failed: 1,
    });
  });

  it("parses the calls of an older session out of the output's footer", () => {
    const data = codemodeData(script({ output: `mean 5.01\n\n${FOOTER}` }));
    expect(data.output).toBe("mean 5.01");
    expect(data.calls).toEqual([
      { name: "qdash_list_chips", status: "done", durationMs: 12 },
      {
        name: "qdash_get_qubit",
        status: "error",
        durationMs: 40,
        error: "QDash answered 503: retry later",
      },
    ]);
    expect(data.failed).toBe(1);
  });

  it("reads a footer that stands alone, and a call line without a duration", () => {
    expect(splitCodemodeOutput("Tool calls: 1\nunknown   qdash_query")).toEqual({
      stdout: "",
      calls: [{ name: "qdash_query", status: "unknown" }],
      total: 1,
      failed: 0,
    });
    // A tail-trimmed output keeps its footer.
    expect(splitCodemodeOutput(`…tail\n\n${FOOTER}`).stdout).toBe("…tail");
  });

  it("keeps text a script printed that only looks like a footer", () => {
    for (const output of [
      "Tool calls: 3 as planned",
      "Tool calls: 1\nthis line is not a call line",
      "header\nTool calls: 1\ndone      qdash_query (1 ms)",
      "Tool calls: 1",
    ]) {
      expect(splitCodemodeOutput(output)).toEqual({ stdout: output, calls: [] });
    }
  });

  it("shows no call lines as printed output when an old runtime cut the footer's header away", () => {
    const calls = [
      { name: "qdash_list_chips", status: "done", durationMs: 12 },
      { name: "qdash_get_qubit", status: "error", durationMs: 40, error: "QDash answered 503" },
    ];
    // The tail kept only the call lines; the header and everything printed before it are gone.
    const clipped = codemodeData(
      script({
        status: "error",
        output:
          "…ips (12 ms)\ndone      qdash_list_chips (12 ms)\nerror     qdash_get_qubit (40 ms): QDash answered 503",
        codemodeCalls: calls,
      }),
    );
    expect(clipped.output).toBe("");
    expect(clipped.calls).toEqual(calls);
    // Cut inside the printed text instead, the footer survives whole and the printed tail stays.
    const tail = codemodeData(
      script({ output: `…the printed tail\n\n${FOOTER}`, codemodeCalls: calls }),
    );
    expect(tail.output).toBe("…the printed tail");
    // A whole output that is not cut keeps what it printed, footer or not.
    expect(codemodeData(script({ output: "4", codemodeCalls: calls })).output).toBe("4");
    // Without a listed call, nothing says the output ends in a footer, so it is all printed text.
    const plain = "…done      qdash_list_chips (12 ms)";
    expect(codemodeData(script({ output: plain })).output).toBe(plain);
  });

  it("counts every call of a capped list, failed calls past the cap included", () => {
    const listed = Array.from({ length: 200 }, (_, i) => ({ name: `t${i}`, status: "done" }));
    const data = codemodeData(
      script({
        status: "error",
        codemodeCalls: listed,
        codemodeCallsTotal: 201,
        codemodeCallsFailed: 1,
      }),
    );
    expect(data.calls).toHaveLength(200);
    expect(data.total).toBe(201);
    expect(data.failed).toBe(1);
    // A legacy step without the counts reads them off its list.
    const legacy = codemodeData(script({ codemodeCalls: listed.slice(0, 3) }));
    expect([legacy.total, legacy.failed]).toEqual([3, 0]);
    // A footer that lists fewer lines than its header counts still gives the header's counts.
    const footer = codemodeData(
      script({ output: "Tool calls: 250, 2 failed\ndone      qdash_query (1 ms)" }),
    );
    expect([footer.calls.length, footer.total, footer.failed]).toEqual([1, 250, 2]);
  });

  it("is empty without output or arguments, and reads the draft while drafting", () => {
    expect(codemodeData(script({ args: undefined, output: undefined }))).toEqual({
      script: undefined,
      output: "",
      calls: [],
      total: 0,
      failed: 0,
    });
    const drafting = codemodeData(
      script({ status: "drafting", args: undefined, draft: { code: "await tools." } }),
    );
    expect(drafting.script).toBe("await tools.");
  });

  it("says why a failed script failed: its last printed line, else its first failed call", () => {
    const printed = script({ status: "error", output: `fetching\nTypeError: x is undefined\n` });
    expect(codemodeFailure(printed, codemodeData(printed))).toBe("TypeError: x is undefined");

    const callOnly = script({
      status: "error",
      output: FOOTER,
      codemodeCalls: [{ name: "qdash_get_qubit", status: "error", error: "QDash answered 503" }],
    });
    expect(codemodeFailure(callOnly, codemodeData(callOnly))).toBe(
      "qdash_get_qubit: QDash answered 503",
    );

    const long = script({ status: "error", output: "e".repeat(400) });
    expect(codemodeFailure(long, codemodeData(long))).toBe(`${"e".repeat(160)}…`);

    const done = script({ output: "fine" });
    expect(codemodeFailure(done, codemodeData(done))).toBeNull();
    const silent = script({ status: "error", output: undefined });
    expect(codemodeFailure(silent, codemodeData(silent))).toBeNull();
  });

  it("names a tool call in words", () => {
    expect(callLabel("qdash_get_qubit")).toBe("Get qubit");
    expect(callLabel("tool_search")).toBe("Tool search");
    expect(callLabel("qdash_")).toBe("qdash_");
  });
});
