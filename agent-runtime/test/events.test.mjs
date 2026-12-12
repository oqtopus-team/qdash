import {
  MAX_TOOL_OUTPUT_CHARS,
  MAX_TRIAGE_CONTEXT_BYTES,
  MAX_TRIAGE_REPORT_BYTES,
} from "../src/presentation/events.ts";
import assert from "node:assert/strict";
import { test } from "node:test";

import { encodeLine, formatSettledDetail, toNdjsonEvents } from "../src/presentation/events.ts";

test("tool start becomes a tool_start line", () => {
  assert.deepEqual(
    toNdjsonEvents({ type: "tool_execution_start", toolName: "qdash_get_timeseries" }),
    [{ type: "tool_start", name: "qdash_get_timeseries" }],
  );
});

test("tool end becomes a tool_end line", () => {
  assert.deepEqual(
    toNdjsonEvents({
      type: "tool_execution_end",
      toolName: "qdash_get_timeseries",
      isError: false,
      result: { details: {} },
    }),
    [{ type: "tool_end", name: "qdash_get_timeseries", isError: false }],
  );
});

test("tool results may have non-object JSON details", () => {
  for (const details of [null, "text", 42, false, []]) {
    assert.deepEqual(
      toNdjsonEvents({ type: "tool_execution_end", toolName: "qdash_query", result: { details } }),
      [{ type: "tool_end", name: "qdash_query", isError: false }],
    );
  }
});

test("a chart in tool details is emitted before tool_end", () => {
  const chart = { data: [{ x: [1], y: [2] }], layout: { title: "T1" } };
  assert.deepEqual(
    toNdjsonEvents({
      type: "tool_execution_end",
      toolName: "render_chart",
      isError: false,
      result: { details: { chart } },
    }),
    [
      { type: "chart", chart },
      { type: "tool_end", name: "render_chart", isError: false },
    ],
  );
});

test("an evaluation tool's prompt and model travel with tool_end", () => {
  const details = {
    prompt: "Reference for this experiment:\n## Experiment: CheckRabi",
    model: {
      provider: "openai-compatible-evaluation",
      modelId: "nvidia/Ising-Calibration-1.5-31B-NVFP4",
    },
    diagnosis: { success: true },
  };
  assert.deepEqual(
    toNdjsonEvents({ type: "tool_execution_end", toolName: "qcal_evaluate", result: { details } }),
    [
      {
        type: "tool_end",
        name: "qcal_evaluate",
        evaluation: {
          prompt: details.prompt,
          model: "openai-compatible-evaluation/nvidia/Ising-Calibration-1.5-31B-NVFP4",
        },
        isError: false,
      },
    ],
  );
  // A fallback judge is flagged; details without a prompt add nothing.
  const [withFallback] = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "qcal_evaluate",
    result: { details: { prompt: "p", fallback: true } },
  });
  assert.deepEqual(withFallback.evaluation, { prompt: "p", fallback: true });
  const [plain] = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "qdash_query",
    result: { details: { model: { provider: "a", modelId: "b" } } },
  });
  assert.equal("evaluation" in plain, false);
});

test("failed tools keep the error flag", () => {
  const [event] = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "qdash_query",
    isError: true,
  });
  assert.equal(event.isError, true);
});

test("durable tool-result entries expose chart details and failures", () => {
  const events = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "render_chart",
    entry: {
      model: [
        {
          role: "toolResult",
          isError: true,
          details: { chart: { data: [{ y: [1] }], layout: { title: "T1" } } },
        },
      ],
    },
  });
  assert.equal(events[0].type, "chart");
  assert.deepEqual(events[0].chart.layout, { title: "T1" });
  assert.deepEqual(events[1], { type: "tool_end", name: "render_chart", isError: true });
});

test("tool start and end carry the call id and args when present", () => {
  assert.deepEqual(
    toNdjsonEvents({
      type: "tool_execution_start",
      toolName: "qdash_get_timeseries",
      toolCallId: "call_1",
      args: { qid: "0" },
    }),
    [{ type: "tool_start", name: "qdash_get_timeseries", id: "call_1", args: { qid: "0" } }],
  );
  assert.deepEqual(
    toNdjsonEvents({ type: "tool_execution_end", toolName: "qdash_query", toolCallId: "call_1" }),
    [{ type: "tool_end", name: "qdash_query", isError: false, id: "call_1" }],
  );
});

test("text and thinking deltas are forwarded in order", () => {
  assert.deepEqual(
    toNdjsonEvents({
      type: "message_update",
      changes: [
        { type: "thinking_start" },
        { type: "thinking_delta", delta: "Let me " },
        { type: "text_delta", delta: "T1 is " },
        { type: "toolcall_delta", delta: '{"q' },
        { type: "text_delta", delta: "" },
      ],
    }),
    [
      { type: "thinking_delta", delta: "Let me " },
      { type: "text_delta", delta: "T1 is " },
    ],
  );
});

test("ask and approval requests become their own lines", () => {
  const ask = { question: "Which qubit?", options: [{ label: "Q32" }, { label: "Q33" }] };
  const approval = { id: "call-1", tool: "qdash_execute_agent_action", label: "Execute", args: {} };
  assert.deepEqual(
    toNdjsonEvents({
      type: "tool_execution_end",
      toolName: "ask_user",
      result: { details: { ask } },
    }),
    [
      { type: "ask", ask },
      { type: "tool_end", name: "ask_user", isError: false },
    ],
  );
  const [line] = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "qdash_execute_agent_action",
    entry: { model: [{ role: "toolResult", details: { approval } }] },
  });
  assert.deepEqual(line, { type: "approval", approval });
});

test("unrelated events are dropped", () => {
  assert.deepEqual(toNdjsonEvents({ type: "message_update" }), []);
  assert.deepEqual(toNdjsonEvents({ type: "agent_end" }), []);
});

test("lines are newline terminated json", () => {
  assert.equal(encodeLine({ type: "tool_start", name: "x" }), '{"type":"tool_start","name":"x"}\n');
});

test("a ping line carries no content", () => {
  assert.equal(encodeLine({ type: "ping" }), '{"type":"ping"}\n');
});

test("figures a tool fetched travel with tool_end as paths", () => {
  const events = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "qdash_get_task_figures",
    toolCallId: "c7",
    isError: false,
    result: {
      details: {
        tool: "qdash_get_task_figures",
        path: "exec/20261006-001/CheckRabi_0.png",
        mediaType: "image/png",
        base64: "AAAA",
        figurePaths: ["exec/20261006-001/CheckRabi_0.png", "exec/20261006-001/CheckRabi_1.png"],
      },
    },
  });
  assert.deepEqual(events, [
    {
      type: "tool_end",
      name: "qdash_get_task_figures",
      id: "c7",
      isError: false,
      figures: ["exec/20261006-001/CheckRabi_0.png", "exec/20261006-001/CheckRabi_1.png"],
    },
  ]);
  // A JSON figure is not an image; a tool without figures adds nothing.
  const json = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "qdash_get_figure",
    isError: false,
    result: { details: { path: "a.json", mediaType: "application/json", figurePaths: [] } },
  });
  assert.equal("figures" in json[0], false);
});

test("formatSettledDetail appends the provider error text to an unanswered reason", () => {
  assert.equal(formatSettledDetail(undefined), "");
  assert.equal(formatSettledDetail(""), "");
  assert.equal(
    formatSettledDetail("400: tool choice requires --enable-auto-tool-choice"),
    ": 400: tool choice requires --enable-auto-tool-choice",
  );
  assert.equal(formatSettledDetail({ code: 400 }), ': {"code":400}');
});

test("a stamped evaluation result also carries the record the API stores", () => {
  const [end] = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "qcal_evaluate",
    toolCallId: "c1",
    isError: false,
    result: {
      details: {
        prompt: "p",
        model: { provider: "openai-compatible-evaluation", modelId: "ising" },
        diagnosis: { success: true },
        host: {
          context: "ctx",
          task_name: "CheckRabi",
          figures: [],
          knowledge: null,
          task_id: "task-7",
          duration_ms: 12,
        },
      },
    },
  });
  assert.equal(end.evaluation.model, "openai-compatible-evaluation/ising");
  assert.equal(end.evaluation.record.task_id, "task-7");
  assert.equal(end.evaluation.record.mode, "planner");
  assert.deepEqual(end.evaluation.record.evaluation.diagnosis, { success: true });
  assert.equal(end.evaluation.record.evaluation.duration_ms, 12);
});

test("a workspace tool's answer travels with tool_end; a QDash tool's does not", () => {
  assert.deepEqual(
    toNdjsonEvents({
      type: "tool_execution_end",
      toolName: "bash",
      isError: true,
      result: { structuredOutput: { output: "ls: no such file\n", truncated: false, exitCode: 2 } },
    }),
    [{ type: "tool_end", name: "bash", output: "ls: no such file", exitCode: 2, isError: true }],
  );
  assert.deepEqual(
    toNdjsonEvents({
      type: "tool_execution_end",
      toolName: "write",
      result: { structuredOutput: "Wrote 12 bytes to data.csv" },
    }),
    [{ type: "tool_end", name: "write", output: "Wrote 12 bytes to data.csv", isError: false }],
  );
  assert.deepEqual(
    toNdjsonEvents({
      type: "tool_execution_end",
      toolName: "qdash_query",
      result: { structuredOutput: "secret-ish payload" },
    }),
    [{ type: "tool_end", name: "qdash_query", isError: false }],
  );
  // Without a structured output (a result the harness wrote), the entry's text is used.
  assert.deepEqual(
    toNdjsonEvents({
      type: "tool_execution_end",
      toolName: "edit",
      isError: true,
      entry: {
        model: [
          { role: "toolResult", isError: true, content: [{ type: "text", text: "interrupted" }] },
        ],
      },
    }),
    [{ type: "tool_end", name: "edit", output: "interrupted", isError: true }],
  );
});

test("a long answer keeps its tail", () => {
  const long = "x".repeat(MAX_TOOL_OUTPUT_CHARS) + "TAIL";
  const [event] = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "read",
    result: { structuredOutput: long },
  });
  assert.equal(event.output.length, MAX_TOOL_OUTPUT_CHARS + 1);
  assert.ok(event.output.startsWith("…") && event.output.endsWith("TAIL"));
});

test("a tool call being written streams as a draft and argument deltas", () => {
  assert.deepEqual(
    toNdjsonEvents({
      type: "message_update",
      changes: [
        {
          type: "toolcall_start",
          contentIndex: 1,
          block: { type: "toolCall", id: "call_1", name: "write", arguments: {} },
        },
        { type: "toolcall_delta", contentIndex: 1, path: ["path"], delta: "fit.py" },
        { type: "toolcall_delta", contentIndex: 1, path: ["content"], delta: "import numpy" },
        { type: "toolcall_delta", contentIndex: 1, path: ["content"], delta: "" },
        { type: "text_delta", contentIndex: 0, delta: "Now " },
      ],
    }),
    [
      { type: "tool_draft", name: "write", index: 1, id: "call_1" },
      { type: "tool_args_delta", index: 1, path: ["path"], delta: "fit.py" },
      { type: "tool_args_delta", index: 1, path: ["content"], delta: "import numpy" },
      { type: "text_delta", delta: "Now " },
    ],
  );
});

test("a proposed edit is emitted before tool_end", () => {
  const edit = { summary: "Add T2", code: "new", flowName: "t1" };
  assert.deepEqual(
    toNdjsonEvents({
      type: "tool_execution_end",
      toolName: "propose_code_edit",
      result: { details: { edit } },
    }),
    [
      { type: "edit", edit },
      { type: "tool_end", name: "propose_code_edit", isError: false },
    ],
  );
});

test("a placed steer becomes a steer line with where it landed", () => {
  assert.deepEqual(
    toNdjsonEvents({
      type: "steer_placed",
      requestId: "s1",
      entryId: "12",
      text: "Use Q5",
      answer: "T1 is 42 us.",
    }),
    [
      {
        type: "steer",
        request_id: "s1",
        status: "applied",
        entry_id: "12",
        text: "Use Q5",
        answer: "T1 is 42 us.",
      },
    ],
  );
  assert.deepEqual(toNdjsonEvents({ type: "steer_placed", entryId: "12" }), []);
});

test("a successful qdash_create_calibration_session result carries the created session, typed", () => {
  // The details the pi-qdash tool writes after QDash created the session
  // (packages/pi-qdash/tests/calibration-session-tool.test.mjs checks the producer side).
  const details = {
    tool: "qdash_create_calibration_session",
    chipId: "64Qv3",
    calibrationSessionId: "cs-1",
    data: { calibration_session_id: "cs-1", objective: "Bring up qubits 0 and 1" },
  };
  const end = (event) =>
    toNdjsonEvents({
      type: "tool_execution_end",
      toolName: "qdash_create_calibration_session",
      ...event,
    }).find((line) => line.type === "tool_end");
  assert.deepEqual(end({ result: { details } }).calibrationSession, {
    calibrationSessionId: "cs-1",
    chipId: "64Qv3",
  });
  // Replayed from the durable entry, the same.
  assert.deepEqual(
    end({ entry: { model: [{ role: "toolResult", details }] }, entryId: "e1" }).calibrationSession,
    { calibrationSessionId: "cs-1", chipId: "64Qv3" },
  );
  // A failed or refused call, or a durable error result, created nothing.
  assert.equal("calibrationSession" in end({ isError: true, result: { details } }), false);
  assert.equal(
    "calibrationSession" in
      end({ entry: { model: [{ role: "toolResult", isError: true, details }] } }),
    false,
  );
  // The model's arguments never name it: no details, no session.
  assert.equal("calibrationSession" in end({ args: { calibrationSessionId: "cs-1" } }), false);
  // Details not written by this tool, or a malformed ID, are ignored.
  assert.equal(
    "calibrationSession" in end({ result: { details: { ...details, tool: "other" } } }),
    false,
  );
  assert.equal(
    "calibrationSession" in
      end({ result: { details: { ...details, calibrationSessionId: "cs 1/../x" } } }),
    false,
  );
  // Another tool's details with the same fields do not count.
  const other = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "qdash_get_calibration_session",
    result: { details },
  }).find((line) => line.type === "tool_end");
  assert.equal("calibrationSession" in other, false);
});

test("a successful qdash_build_execution_triage_context result carries its context for the diagnosis bundle", () => {
  // The details pi-qdash's toTextToolResult writes (packages/pi-qdash/tests/execution-triage-tool.test.mjs).
  const context = { execution: { execution_id: "e-1" }, flagged_qids: ["46"], qubits: [] };
  const details = {
    tool: "qdash_build_execution_triage_context",
    webBaseUrl: "http://qdash.test",
    data: context,
  };
  const end = (event) =>
    toNdjsonEvents({
      type: "tool_execution_end",
      toolName: "qdash_build_execution_triage_context",
      ...event,
    }).find((line) => line.type === "tool_end");
  assert.deepEqual(end({ result: { details } }).triageContext, context);
  assert.deepEqual(
    end({ entry: { model: [{ role: "toolResult", details }] }, entryId: "e1" }).triageContext,
    context,
  );
  // A failed call, details from another tool, or no object context carry nothing.
  assert.equal("triageContext" in end({ isError: true, result: { details } }), false);
  assert.equal(
    "triageContext" in end({ result: { details: { ...details, tool: "qdash_query" } } }),
    false,
  );
  assert.equal(
    "triageContext" in end({ result: { details: { ...details, data: [context] } } }),
    false,
  );
  const other = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "qdash_query",
    result: { details },
  });
  assert.equal("triageContext" in other[0], false);
});

test("a successful qdash_submit_triage_report result carries its report for the triage to keep", () => {
  // The details pi-qdash's submit tool writes (packages/pi-qdash/tests/submit-triage-report-tool.test.mjs).
  const report = {
    schema_version: 1,
    findings: [
      {
        subject: { kind: "qubit", id: "46" },
        cause: "device",
        status: "no_action_needed",
        confidence: "high",
        summary: "s",
        evidence: "e",
        next_step: "n",
      },
    ],
  };
  const details = {
    tool: "qdash_submit_triage_report",
    triage_report: report,
    data: { triage_report: report, warnings: [] },
  };
  const end = (event) =>
    toNdjsonEvents({
      type: "tool_execution_end",
      toolName: "qdash_submit_triage_report",
      ...event,
    }).find((line) => line.type === "tool_end");
  assert.deepEqual(end({ result: { details } }).triageReport, report);
  assert.deepEqual(
    end({ entry: { model: [{ role: "toolResult", details }] }, entryId: "e1" }).triageReport,
    report,
  );
  // A refused call, details from another tool, or a report that is not an object carry nothing.
  assert.equal("triageReport" in end({ isError: true, result: { details } }), false);
  assert.equal(
    "triageReport" in end({ result: { details: { ...details, tool: "qdash_query" } } }),
    false,
  );
  assert.equal(
    "triageReport" in end({ result: { details: { ...details, triage_report: [report] } } }),
    false,
  );
  const other = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "qdash_query",
    result: { details },
  });
  assert.equal("triageReport" in other[0], false);
  // Neither field leaks into the other's slot.
  assert.equal("triageContext" in end({ result: { details } }), false);
});

test("credentials written into a forwarded triage report are redacted before the stream", () => {
  // As a tool that did not redact its own report (a trusted replacement) would hand it over.
  const report = {
    schema_version: 1,
    findings: [
      {
        subject: { kind: "qubit", id: "46" },
        cause: "parameter",
        status: "action_proposed",
        confidence: "medium",
        summary: "Login failed with token=t-42 at start.",
        evidence: "Log shows Authorization: Bearer abc.def-ghi",
        next_step: "n",
        proposed_action: {
          kind: "run_task",
          task_name: "CheckRabi",
          rationale: "r",
          parameters: { api_key: "k-1", note: "x-api-key: k-2", shots: 1024 },
        },
      },
    ],
  };
  const [line] = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "qdash_submit_triage_report",
    result: { details: { tool: "qdash_submit_triage_report", triage_report: report } },
  });
  const [finding] = line.triageReport.findings;
  assert.equal(finding.summary, "Login failed with token=[redacted] at start.");
  assert.equal(finding.evidence, "Log shows Authorization: [redacted]");
  assert.deepEqual(finding.proposed_action.parameters, {
    api_key: "[redacted]",
    note: "x-api-key: [redacted]",
    shots: 1024,
  });
  for (const secret of ["t-42", "abc.def-ghi", "k-1", "k-2"])
    assert.equal(JSON.stringify(line).includes(secret), false, secret);
  // The tool's own details are left as they were.
  assert.equal(report.findings[0].evidence, "Log shows Authorization: Bearer abc.def-ghi");
});

test("the forwarding bound is the shared contract's, counted as compact JSON in UTF-8", () => {
  assert.equal(MAX_TRIAGE_REPORT_BYTES, 200_000);
  const forward = (report) =>
    toNdjsonEvents({
      type: "tool_execution_end",
      toolName: "qdash_submit_triage_report",
      result: { details: { tool: "qdash_submit_triage_report", triage_report: report } },
    })[0];
  const sized = (bytes) => {
    const report = { schema_version: 1, findings: [], overall_summary: "" };
    const overhead = Buffer.byteLength(JSON.stringify(report), "utf8");
    // Each "あ" is three bytes in UTF-8; the rest is padded with ASCII.
    const wide = Math.floor((bytes - overhead) / 3);
    report.overall_summary = "あ".repeat(wide) + "x".repeat(bytes - overhead - wide * 3);
    assert.equal(Buffer.byteLength(JSON.stringify(report), "utf8"), bytes);
    return report;
  };
  assert.ok("triageReport" in forward(sized(MAX_TRIAGE_REPORT_BYTES)));
  assert.equal("triageReport" in forward(sized(MAX_TRIAGE_REPORT_BYTES + 1)), false);
});

test("a triage report larger than the bound is left out of the stream", () => {
  const huge = {
    schema_version: 1,
    findings: [],
    overall_summary: "x".repeat(MAX_TRIAGE_REPORT_BYTES),
  };
  const [line] = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "qdash_submit_triage_report",
    result: { details: { tool: "qdash_submit_triage_report", triage_report: huge } },
  });
  assert.equal(line.type, "tool_end");
  assert.equal("triageReport" in line, false);
});

test("a triage context larger than the bound is left out of the stream", () => {
  const huge = { qubits: [{ note: "x".repeat(MAX_TRIAGE_CONTEXT_BYTES) }] };
  const [line] = toNdjsonEvents({
    type: "tool_execution_end",
    toolName: "qdash_build_execution_triage_context",
    result: { details: { tool: "qdash_build_execution_triage_context", data: huge } },
  });
  assert.equal(line.type, "tool_end");
  assert.equal("triageContext" in line, false);
});
