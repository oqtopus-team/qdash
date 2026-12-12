import assert from "node:assert/strict";
import test from "node:test";

import {
  hydrateEvaluationArgs,
  isImageData,
  recordedFigureIndices,
  selectEvaluationFigures,
} from "../.test-dist/lib/qcal/qcal-hydration.js";
import { branchMessagesNewestFirst, installQcalHydration } from "../.test-dist/lib/qcal/qcal-hydration-hook.js";

const png = (fill) => Buffer.from(`\x89PNG\r\n\x1a\n${fill.repeat(80)}`, "latin1").toString("base64");
const RABI = png("r");
const T1 = png("t");
const ATTACHED = png("a");
const image = (data) => ({ type: "image", data, mimeType: "image/png" });
const figure = (data, taskName, taskId = `${taskName}-id`) => ({
  content: [{ type: "text", text: "figure" }, image(data)],
  details: { tool: "qdash_get_task_figures", taskId, taskName },
});

const PARAMETERS = {
  properties: {
    task_name: {},
    knowledge: {},
    criteria: {},
    images: {},
    examples: {},
    use_examples: {},
    max_images: {},
  },
};
const KNOWLEDGE = {
  reference: { background: "Rabi background", statuses: { SUCCESS: "ok", FAIL: "bad" } },
  examples: [
    {
      id: "e1",
      status: "SUCCESS",
      diagnosis: "fine",
      figures: [{ base64_data: png("e"), mime_type: "image/png", path: "e1.png" }],
    },
  ],
};

test("only real image bytes count as a model's own figure", () => {
  assert.equal(isImageData(RABI), true);
  assert.equal(isImageData(Buffer.from(`\xff\xd8\xff${"j".repeat(80)}`, "latin1").toString("base64")), true);
  for (const data of [
    "<image 1>",
    "see attached",
    "A".repeat(120),
    Buffer.from("x".repeat(90)).toString("base64"),
    42,
    undefined,
  ]) {
    assert.equal(isImageData(data), false, String(data).slice(0, 20));
  }
});

test("figures are taken only from the requested task", () => {
  // Newest first: a T1 figure after a Rabi figure.
  const messages = [figure(T1, "CheckT1"), figure(RABI, "CheckRabi")];
  assert.deepEqual(selectEvaluationFigures(messages, { taskName: "CheckRabi" }), {
    images: [image(RABI)],
    taskId: "CheckRabi-id",
    taskName: "CheckRabi",
  });
  assert.deepEqual(selectEvaluationFigures(messages, { taskName: "checkrabi" }).taskName, "CheckRabi");
  assert.deepEqual(selectEvaluationFigures(messages, {}).images, [image(T1)]);
  assert.deepEqual(selectEvaluationFigures(messages, { taskName: "CheckRamsey" }), { images: [] });
  // An unlabeled attachment counts until a figure of another task is newer than it.
  assert.deepEqual(
    selectEvaluationFigures([{ content: [image(ATTACHED)] }, figure(T1, "CheckT1")], { taskName: "CheckRabi" }).images,
    [image(ATTACHED)],
  );
  assert.deepEqual(
    selectEvaluationFigures([figure(T1, "CheckT1"), { content: [image(ATTACHED)] }], { taskName: "CheckRabi" }).images,
    [],
  );
  // qdash_build_qcal_evidence records the task in its evidence.
  const evidence = {
    content: [image(RABI)],
    details: { tool: "qdash_build_qcal_evidence", taskId: "t9", evidence: { id: "t9", task: { name: "CheckRabi" } } },
  };
  assert.equal(selectEvaluationFigures([evidence], { taskName: "CheckRabi" }).taskId, "t9");
});

const MARKED = png("m");
const RAW = png("w");
const OTHER_QUBIT = png("o");
const indexed = (data, taskName, taskId, figureIndex) => ({
  content: [{ type: "text", text: "figure" }, image(data)],
  details: { tool: "qdash_get_task_figures", taskId, taskName, figureIndex },
});

test("task_id and figure_index target a figure already fetched, never another one", () => {
  // Newest first, as in the live trace: the marked plot (index 0) then the raw plot (index 1) of one spectroscopy.
  const spectroscopy = [
    indexed(RAW, "CheckResonatorSpectroscopy", "fbf0", 1),
    indexed(MARKED, "CheckResonatorSpectroscopy", "fbf0", 0),
  ];
  assert.deepEqual(
    selectEvaluationFigures(spectroscopy, { taskName: "CheckResonatorSpectroscopy", taskId: "fbf0", figureIndex: 0 }),
    { images: [image(MARKED)], taskId: "fbf0", taskName: "CheckResonatorSpectroscopy" },
  );
  assert.deepEqual(selectEvaluationFigures(spectroscopy, { figureIndex: 0 }).images, [image(MARKED)]);
  assert.deepEqual(selectEvaluationFigures(spectroscopy, { taskId: "fbf0" }).images, [image(RAW)]);

  // Two results of one task (two qubits): task_id picks the older one, even behind another task's figure.
  const mapping = [
    figure(T1, "CheckT1"),
    indexed(OTHER_QUBIT, "CheckResonatorQubitMapping", "new", 0),
    indexed(RABI, "CheckResonatorQubitMapping", "old", 0),
  ];
  assert.deepEqual(selectEvaluationFigures(mapping, { taskName: "CheckResonatorQubitMapping", taskId: "old" }).images, [
    image(RABI),
  ]);
  assert.deepEqual(selectEvaluationFigures(mapping, { taskName: "CheckResonatorQubitMapping" }).images, [
    image(OTHER_QUBIT),
  ]);

  // A target that matches nothing yields no figure rather than a substitute.
  assert.deepEqual(selectEvaluationFigures(mapping, { taskName: "CheckResonatorQubitMapping", taskId: "missing" }), {
    images: [],
  });
  assert.deepEqual(selectEvaluationFigures(spectroscopy, { taskId: "fbf0", figureIndex: 2 }), { images: [] });
  // A task_id recorded under another task name conflicts with task_name.
  assert.deepEqual(selectEvaluationFigures(mapping, { taskName: "CheckRabi", taskId: "old" }), { images: [] });
  // Unlabeled attachments and figures without a recorded index never match a target.
  assert.deepEqual(selectEvaluationFigures([{ content: [image(ATTACHED)] }], { taskId: "fbf0" }), { images: [] });
  assert.deepEqual(selectEvaluationFigures([figure(RABI, "CheckRabi", "r1")], { taskId: "r1", figureIndex: 0 }), {
    images: [],
  });
  assert.deepEqual(selectEvaluationFigures([figure(RABI, "CheckRabi", "r1")], { taskId: "r1" }).images, [image(RABI)]);
});

test("qcal_evidence records the index of each embedded figure for figure_index", () => {
  const evidence = {
    content: [{ type: "text", text: "evidence" }, image(MARKED), image(RAW)],
    details: {
      tool: "qdash_build_qcal_evidence",
      taskId: "t9",
      figureIndices: [0, 1],
      evidence: { id: "t9", task: { name: "CheckRabi" } },
    },
  };
  assert.deepEqual(recordedFigureIndices(evidence.details, 2), [0, 1]);
  assert.deepEqual(recordedFigureIndices({ figureIndex: 3 }, 1), [3]);
  assert.deepEqual(recordedFigureIndices({ figureIndex: 3 }, 2), [undefined, undefined]);
  assert.deepEqual(selectEvaluationFigures([evidence], { taskId: "t9", figureIndex: 0 }).images, [image(MARKED)]);
  assert.deepEqual(selectEvaluationFigures([evidence], { taskId: "t9", figureIndex: 1 }).images, [image(RAW)]);
  assert.deepEqual(selectEvaluationFigures([evidence], { taskId: "t9", figureIndex: 2 }).images, []);
});

test("task_id and figure_indices collect several fetched figures in the requested order", () => {
  const spectroscopy = [
    indexed(MARKED, "CheckResonatorSpectroscopy", "fbf0", 0),
    indexed(RAW, "CheckResonatorSpectroscopy", "fbf0", 1),
  ];
  assert.deepEqual(
    selectEvaluationFigures(spectroscopy, {
      taskName: "CheckResonatorSpectroscopy",
      taskId: "fbf0",
      figureIndices: [1, 0],
    }),
    { images: [image(RAW), image(MARKED)], taskId: "fbf0", taskName: "CheckResonatorSpectroscopy" },
  );
  assert.deepEqual(selectEvaluationFigures(spectroscopy, { taskId: "fbf0", figureIndices: [0, 1] }).images, [
    image(MARKED),
    image(RAW),
  ]);
  // `max` limits newest-figure selection only; every requested index is returned.
  assert.deepEqual(selectEvaluationFigures(spectroscopy, { taskId: "fbf0", figureIndices: [1, 0], max: 1 }).images, [
    image(RAW),
    image(MARKED),
  ]);

  // One multi-figure result (qdash_build_qcal_evidence) serves both indices.
  const evidence = {
    content: [{ type: "text", text: "evidence" }, image(MARKED), image(RAW)],
    details: {
      tool: "qdash_build_qcal_evidence",
      taskId: "t9",
      figureIndices: [0, 1],
      evidence: { id: "t9", task: { name: "CheckQubitSpectroscopy" } },
    },
  };
  assert.deepEqual(
    selectEvaluationFigures([evidence], { taskName: "CheckQubitSpectroscopy", taskId: "t9", figureIndices: [1, 0] }),
    { images: [image(RAW), image(MARKED)], taskId: "t9", taskName: "CheckQubitSpectroscopy" },
  );
  // A single-figure result and a multi-figure result of the same task result combine; the newest copy of an index wins.
  const mixed = [indexed(OTHER_QUBIT, "CheckQubitSpectroscopy", "t9", 1), evidence];
  assert.deepEqual(selectEvaluationFigures(mixed, { taskId: "t9", figureIndices: [1, 0] }).images, [
    image(OTHER_QUBIT),
    image(MARKED),
  ]);

  // Any missing index yields no figure at all, never a partial set or another task's figure.
  assert.deepEqual(selectEvaluationFigures(spectroscopy, { taskId: "fbf0", figureIndices: [1, 2] }), { images: [] });
  assert.deepEqual(
    selectEvaluationFigures(
      [
        indexed(MARKED, "CheckResonatorSpectroscopy", "fbf0", 0),
        indexed(RAW, "CheckResonatorSpectroscopy", "other", 1),
      ],
      { taskId: "fbf0", figureIndices: [1, 0] },
    ),
    { images: [] },
  );
  assert.deepEqual(
    selectEvaluationFigures(spectroscopy, { taskName: "CheckRabi", taskId: "fbf0", figureIndices: [1, 0] }),
    { images: [] },
  );
  assert.deepEqual(selectEvaluationFigures(spectroscopy, { figureIndices: [1, 0] }), { images: [] });
});

test("hydration fills figure_indices in order, and leaves a partial target unfilled", async () => {
  const conversation = [
    indexed(MARKED, "CheckResonatorSpectroscopy", "fbf0", 0),
    indexed(RAW, "CheckResonatorSpectroscopy", "fbf0", 1),
    figure(T1, "CheckT1"),
  ];
  let scanned = 0;
  const sources = {
    parameters: PARAMETERS,
    fillKnowledge: false,
    messages: () => {
      scanned += 1;
      return conversation;
    },
    loadKnowledge: async () => undefined,
  };
  const both = await hydrateEvaluationArgs(
    { task_name: "CheckResonatorSpectroscopy", task_id: "fbf0", figure_indices: [1, 0] },
    sources,
  );
  assert.deepEqual(both.args.images, [
    { data: RAW, mimeType: "image/png" },
    { data: MARKED, mimeType: "image/png" },
  ]);
  assert.equal(both.figureTaskId, "fbf0");
  assert.equal(both.summary.figure_origin, "conversation");
  assert.equal(both.summary.figures, 2);

  // One requested index missing: placeholders are dropped and nothing stands in, so qcal_evaluate names the target.
  const partial = await hydrateEvaluationArgs(
    { task_id: "fbf0", figure_indices: [1, 2], images: [{ data: "<image 1>", mimeType: "image/png" }] },
    sources,
  );
  assert.equal("images" in partial.args, false);
  assert.equal(partial.summary.figure_origin, "none");
  assert.equal(partial.figureTaskId, undefined);

  // Real bytes the caller passed with a partial target are evaluated as given, without a scan.
  scanned = 0;
  const own = [{ data: ATTACHED, mimeType: "image/png" }];
  const explicit = await hydrateEvaluationArgs({ task_id: "fbf0", figure_indices: [1, 2], images: own }, sources);
  assert.deepEqual(explicit.args.images, own);
  assert.equal(explicit.summary.figure_origin, "arguments");
  assert.equal(scanned, 0);

  // A malformed figure_indices selects nothing and never scans the conversation.
  const malformed = [
    { task_id: "fbf0", figure_indices: [] },
    { task_id: "fbf0", figure_indices: [1, 1] },
    { task_id: "fbf0", figure_indices: [1, 0.5] },
    { task_id: "fbf0", figure_indices: [-1] },
    { task_id: "fbf0", figure_indices: ["1"] },
    { task_id: "fbf0", figure_indices: [true] },
    { task_id: "fbf0", figure_indices: 1 },
    { task_id: "fbf0", figure_indices: [0, 1, 2, 3, 4] },
    { task_id: "fbf0", figure_index: 0, figure_indices: [1, 0] },
    { figure_indices: [1, 0] },
  ];
  for (const target of malformed) {
    const hydrated = await hydrateEvaluationArgs({ task_name: "CheckResonatorSpectroscopy", ...target }, sources);
    assert.equal("images" in hydrated.args, false, JSON.stringify(target));
    assert.equal(hydrated.summary.figure_origin, "none", JSON.stringify(target));
  }
  assert.equal(scanned, 0);
});

test("hydration passes the targeted figure, and drops all figures when the target is missing", async () => {
  const conversation = [
    indexed(RAW, "CheckResonatorSpectroscopy", "fbf0", 1),
    indexed(MARKED, "CheckResonatorSpectroscopy", "fbf0", 0),
  ];
  const sources = {
    parameters: PARAMETERS,
    fillKnowledge: false,
    messages: () => conversation,
    loadKnowledge: async () => undefined,
  };
  const targeted = await hydrateEvaluationArgs(
    { task_name: "CheckResonatorSpectroscopy", task_id: "fbf0", figure_index: 0 },
    sources,
  );
  assert.deepEqual(targeted.args.images, [{ data: MARKED, mimeType: "image/png" }]);
  assert.equal(targeted.figureTaskId, "fbf0");
  assert.equal(targeted.summary.figure_origin, "conversation");

  // Without a target the newest figure of the task is taken, as before.
  const newest = await hydrateEvaluationArgs({ task_name: "CheckResonatorSpectroscopy" }, sources);
  assert.deepEqual(newest.args.images, [{ data: RAW, mimeType: "image/png" }]);

  // A missing target never falls back to another figure of the conversation.
  for (const target of [{ task_id: "unknown" }, { task_id: "fbf0", figure_index: 5 }]) {
    const missing = await hydrateEvaluationArgs(
      { task_name: "CheckResonatorSpectroscopy", ...target, images: [{ data: "<image 1>", mimeType: "image/png" }] },
      sources,
    );
    assert.equal("images" in missing.args, false, JSON.stringify(target));
    assert.equal(missing.summary.figure_origin, "none");
    assert.equal(missing.figureTaskId, undefined);
  }
});

test("a malformed task_id or figure_index selects no figure instead of the newest one", async () => {
  const conversation = [
    indexed(RAW, "CheckResonatorSpectroscopy", "fbf0", 1),
    indexed(MARKED, "CheckResonatorSpectroscopy", "fbf0", 0),
  ];
  let scanned = 0;
  const sources = {
    parameters: PARAMETERS,
    fillKnowledge: false,
    messages: () => {
      scanned += 1;
      return conversation;
    },
    loadKnowledge: async () => undefined,
  };
  const malformed = [
    { task_id: "" },
    { task_id: "  " },
    { task_id: 42 },
    { task_id: null },
    { figure_index: 0.5 },
    { figure_index: -1 },
    { figure_index: "0" },
    { figure_index: null },
    { task_id: "fbf0", figure_index: 0.5 },
    { task_id: " ", figure_index: 0 },
  ];
  for (const target of malformed) {
    const hydrated = await hydrateEvaluationArgs({ task_name: "CheckResonatorSpectroscopy", ...target }, sources);
    assert.equal("images" in hydrated.args, false, JSON.stringify(target));
    assert.equal(hydrated.summary.figure_origin, "none", JSON.stringify(target));
    assert.equal(hydrated.figureTaskId, undefined, JSON.stringify(target));
  }
  assert.equal(scanned, 0);
  // A task_id with surrounding spaces still names that task result.
  const padded = await hydrateEvaluationArgs({ task_id: " fbf0 ", figure_index: 0 }, sources);
  assert.deepEqual(padded.args.images, [{ data: MARKED, mimeType: "image/png" }]);
});

test("real image bytes the caller passed with a target are evaluated as given", async () => {
  const own = [{ data: ATTACHED, mimeType: "image/png" }];
  let scanned = 0;
  const sources = {
    parameters: PARAMETERS,
    fillKnowledge: false,
    messages: () => {
      scanned += 1;
      return [indexed(MARKED, "CheckResonatorSpectroscopy", "fbf0", 0)];
    },
    loadKnowledge: async () => undefined,
  };
  for (const target of [{ task_id: "missing" }, { task_id: "fbf0", figure_index: 0 }, { figure_index: 0.5 }]) {
    const hydrated = await hydrateEvaluationArgs(
      { task_name: "CheckResonatorSpectroscopy", ...target, images: own },
      sources,
    );
    assert.deepEqual(hydrated.args.images, own, JSON.stringify(target));
    assert.equal(hydrated.summary.figure_origin, "arguments");
  }
  assert.equal(scanned, 0);
  // Without a target, the conversation's figure still replaces copied bytes, as before.
  const untargeted = await hydrateEvaluationArgs({ task_name: "CheckResonatorSpectroscopy", images: own }, sources);
  assert.deepEqual(untargeted.args.images, [{ data: MARKED, mimeType: "image/png" }]);
});

test("one knowledge request fills the reference, criteria, and examples; the model's own reference wins", async () => {
  const loads = [];
  const sources = (messages) => ({
    parameters: PARAMETERS,
    messages: () => messages,
    loadKnowledge: async (name) => {
      loads.push(name);
      return KNOWLEDGE;
    },
  });
  const filled = await hydrateEvaluationArgs(
    { task_name: "CheckRabi", use_examples: true, images: [{ data: "<image 1>", mimeType: "image/png" }] },
    sources([figure(T1, "CheckT1"), figure(RABI, "CheckRabi")]),
  );
  assert.deepEqual(loads, ["CheckRabi"]);
  assert.deepEqual(filled.args.images, [{ data: RABI, mimeType: "image/png" }]);
  assert.equal(filled.args.knowledge, "Rabi background");
  assert.deepEqual(filled.args.criteria, { statuses: { SUCCESS: "ok", FAIL: "bad" } });
  assert.equal(filled.args.examples.length, 1);
  assert.deepEqual(filled.summary, {
    task_name: "CheckRabi",
    figure_origin: "conversation",
    figures: 1,
    figure_task_id: "CheckRabi-id",
    knowledge: "host",
    criteria: true,
    examples: 1,
  });

  loads.length = 0;
  const own = await hydrateEvaluationArgs(
    { task_name: "CheckRabi", knowledge: "mine", images: [{ data: ATTACHED, mimeType: "image/png" }] },
    sources([]),
  );
  assert.deepEqual(loads, []);
  assert.equal(own.args.knowledge, "mine");
  assert.deepEqual(own.args.images, [{ data: ATTACHED, mimeType: "image/png" }]);
  assert.equal(own.summary.figure_origin, "arguments");
  assert.equal(own.summary.knowledge, "arguments");

  const placeholder = await hydrateEvaluationArgs(
    { context: "x", images: [{ data: "A".repeat(100), mimeType: "image/png" }] },
    sources([]),
  );
  assert.equal("images" in placeholder.args, false);
  assert.equal(placeholder.summary.figure_origin, "none");
});

test("an aborted knowledge request fails the hydration", async () => {
  const controller = new AbortController();
  controller.abort();
  await assert.rejects(
    hydrateEvaluationArgs(
      { task_name: "CheckRabi" },
      {
        parameters: PARAMETERS,
        messages: () => [],
        loadKnowledge: async (_name, signal) => {
          if (signal?.aborted) throw new Error("aborted");
          return KNOWLEDGE;
        },
        signal: controller.signal,
      },
    ),
    /aborted/,
  );
});

test("the CLI hook fills the model's qcal_evaluate call in place and records what it filled", async () => {
  const handlers = new Map();
  const pi = {
    on: (event, handler) => handlers.set(event, [...(handlers.get(event) ?? []), handler]),
    getAllTools: () => [{ name: "qcal_evaluate", parameters: PARAMETERS }],
  };
  const loads = [];
  installQcalHydration(pi, {
    loadTaskKnowledge: async (name) => {
      loads.push(name);
      return KNOWLEDGE;
    },
  });
  const entries = [
    { type: "message", message: { role: "user", content: "evaluate" } },
    { type: "message", message: { role: "toolResult", ...figure(RABI, "CheckRabi") } },
    { type: "custom", customType: "qdash-context" },
    { type: "message", message: { role: "toolResult", ...figure(T1, "CheckT1") } },
  ];
  const ctx = { sessionManager: { buildContextEntries: () => entries } };
  const input = { task_name: "CheckRabi", images: [{ data: "<image>", mimeType: "image/png" }] };
  const [onCall] = handlers.get("tool_call");
  assert.equal(await onCall({ toolName: "qcal_evaluate", toolCallId: "q1", input }, ctx), undefined);
  assert.deepEqual(input.images, [{ data: RABI, mimeType: "image/png" }]);
  assert.equal(input.knowledge, "Rabi background");
  assert.deepEqual(loads, ["CheckRabi"]);
  const [onResult] = handlers.get("tool_result");
  const patched = await onResult({ toolName: "qcal_evaluate", toolCallId: "q1", details: { dry_run: true } });
  assert.equal(patched.details.dry_run, true);
  assert.equal(patched.details.hydration.figure_task_id, "CheckRabi-id");
  assert.equal(await onResult({ toolName: "qcal_evaluate", toolCallId: "q1", details: {} }), undefined);

  // A script's call and other tools are not filled.
  const nested = { task_name: "CheckRabi" };
  await onCall({ toolName: "qcal_evaluate", toolCallId: "c1/1", parentToolCallId: "c1", input: nested }, ctx);
  await onCall({ toolName: "other_tool", toolCallId: "o1", input: nested }, ctx);
  assert.deepEqual(nested, { task_name: "CheckRabi" });
  assert.deepEqual(
    [...branchMessagesNewestFirst({ getBranch: () => entries }, 2)].map((message) => message.details?.taskName),
    ["CheckT1", "CheckRabi"],
  );
});

test("hydration preserves explicit criteria in arguments and the effective reference record", async () => {
  const criteria = { guidance: ["explicit"] };
  const result = await hydrateEvaluationArgs(
    { task_name: "CheckRabi", criteria },
    {
      parameters: PARAMETERS,
      messages: () => [],
      loadKnowledge: async () => KNOWLEDGE,
    },
  );
  assert.equal(result.args.knowledge, "Rabi background");
  assert.deepEqual(result.args.criteria, criteria);
  assert.deepEqual(result.reference.criteria, criteria);
});

test("a hydration record never reaches a reused call id, another session, or a branch it was not filled from", async () => {
  const handlers = new Map();
  const pi = {
    on: (event, handler) => handlers.set(event, [...(handlers.get(event) ?? []), handler]),
    getAllTools: () => [{ name: "qcal_evaluate", parameters: PARAMETERS }],
  };
  installQcalHydration(pi, { loadTaskKnowledge: async () => KNOWLEDGE });
  const fire = async (event, payload, ctx) => {
    let last;
    for (const handler of handlers.get(event) ?? []) last = (await handler(payload, ctx)) ?? last;
    return last;
  };
  // Two branches of one session: the active one decides the figure.
  let entries = [{ type: "message", message: { role: "toolResult", ...figure(RABI, "CheckRabi") } }];
  const ctx = { sessionManager: { buildContextEntries: () => entries } };
  const evaluate = (id) => ({ toolName: "qcal_evaluate", toolCallId: id, input: { task_name: "CheckRabi" } });

  // q1 is filled but never reports a result (blocked by a later hook); the id is then reused by another tool.
  await fire("tool_call", evaluate("q1"), ctx);
  await fire("tool_call", { toolName: "other_tool", toolCallId: "q1", input: {} }, ctx);
  assert.equal(await fire("tool_result", { toolName: "other_tool", toolCallId: "q1", details: {} }), undefined);

  // Filled in one session, reported after a new session started with the same id.
  await fire("tool_call", evaluate("q2"), ctx);
  await fire("session_start", { type: "session_start", reason: "new" }, ctx);
  assert.equal(await fire("tool_result", { toolName: "qcal_evaluate", toolCallId: "q2", details: {} }), undefined);

  // After moving to a branch without the figure, a call is filled from that branch only.
  entries = [{ type: "message", message: { role: "user", content: "other branch" } }];
  const input = evaluate("q3").input;
  await fire("tool_call", { ...evaluate("q3"), input }, ctx);
  assert.equal(input.images, undefined);
  const result = await fire("tool_result", { toolName: "qcal_evaluate", toolCallId: "q3", details: {} });
  assert.equal(result.details.hydration.figure_task_id ?? undefined, undefined);
});
