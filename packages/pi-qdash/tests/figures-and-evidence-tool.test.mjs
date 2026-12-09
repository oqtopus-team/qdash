// The figure tools as pi-qdash registers them, against a local QDash serving one task result with
// two figures: the details they record must let qcal_evaluate target either figure by task_id and
// figure_index, without fetching it again.
import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import qdashExtension from "../.test-dist/qdash.js";
import { hydrateEvaluationArgs } from "../.test-dist/lib/qcal/qcal-hydration.js";

const png = (fill) =>
  Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), Buffer.from(fill.repeat(80))]);
const FIGURES = { "/fig/marked.png": png("m"), "/fig/raw.png": png("w") };
const TASK_ID = "fbf0b1eb";

function taskResult() {
  return {
    task_id: TASK_ID,
    task_name: "CheckResonatorSpectroscopy",
    task_type: "qubit",
    qid: "4",
    status: "completed",
    message: "",
    input_parameters: {},
    output_parameters: {},
    run_parameters: {},
    note: {},
    figure_path: Object.keys(FIGURES),
    json_figure_path: [],
    raw_data_path: [],
    start_at: null,
    end_at: null,
    elapsed_time: null,
    execution_id: "ex-1",
    chip_id: "64Qv3",
    flow_name: "bringupv3",
  };
}

async function fakeQDash(t) {
  const server = createServer((request, response) => {
    const url = new URL(request.url, "http://localhost");
    if (url.pathname === `/tasks/${TASK_ID}/result`) {
      response.writeHead(200, { "content-type": "application/json" });
      return response.end(JSON.stringify(taskResult()));
    }
    const figure = url.pathname === "/executions/figure" ? FIGURES[url.searchParams.get("path")] : undefined;
    if (figure) {
      response.writeHead(200, { "content-type": "image/png" });
      return response.end(figure);
    }
    response.writeHead(404, { "content-type": "application/json" });
    response.end(JSON.stringify({ detail: `no ${url.pathname}` }));
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  t.after(() => server.close());
  const directory = await mkdtemp(join(tmpdir(), "pi-qdash-figures-"));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const configPath = join(directory, "config.ini");
  await writeFile(
    configPath,
    `[runtime]\nbase_url = "http://127.0.0.1:${server.address().port}"\napi_token = "user-token"\n`,
    { mode: 0o600 },
  );
  return { profile: "runtime", configPath, useEnv: false };
}

function extensionTools() {
  const tools = new Map();
  qdashExtension({
    registerTool: (tool) => tools.set(tool.name, tool),
    registerCommand() {},
    on() {},
    appendEntry() {},
  });
  return tools;
}

const PARAMETERS = { properties: { task_name: {}, task_id: {}, figure_index: {}, images: {} } };
const hydrate = (args, messages) =>
  hydrateEvaluationArgs(args, {
    parameters: PARAMETERS,
    fillKnowledge: false,
    messages: () => messages,
    loadKnowledge: async () => undefined,
  });

test("qdash_get_task_figures records the figure index it fetched", async (t) => {
  const connection = await fakeQDash(t);
  const tool = extensionTools().get("qdash_get_task_figures");
  const marked = await tool.execute("c1", { ...connection, taskId: TASK_ID, index: 0 });
  const raw = await tool.execute("c2", { ...connection, taskId: TASK_ID, index: 1 });
  assert.equal(marked.details.figureIndex, 0);
  assert.equal(raw.details.figureIndex, 1);
  assert.equal(raw.details.taskName, "CheckResonatorSpectroscopy");
  assert.match(raw.content[0].text, /figure index 1/);
  const defaulted = await tool.execute("c3", { ...connection, taskId: TASK_ID });
  assert.equal(defaulted.details.figureIndex, 0);

  // The marked plot, fetched before the raw one, is judged without fetching it again.
  const newestFirst = [raw, marked];
  const targeted = await hydrate(
    { task_name: "CheckResonatorSpectroscopy", task_id: TASK_ID, figure_index: 0 },
    newestFirst,
  );
  assert.deepEqual(targeted.args.images, [
    { data: FIGURES["/fig/marked.png"].toString("base64"), mimeType: "image/png" },
  ]);
  const untargeted = await hydrate({ task_name: "CheckResonatorSpectroscopy" }, newestFirst);
  assert.deepEqual(untargeted.args.images, [
    { data: FIGURES["/fig/raw.png"].toString("base64"), mimeType: "image/png" },
  ]);
  const missing = await hydrate(
    { task_name: "CheckResonatorSpectroscopy", task_id: TASK_ID, figure_index: 2 },
    newestFirst,
  );
  assert.equal("images" in missing.args, false);
});

test("qdash_build_qcal_evidence records the index of each embedded figure", async (t) => {
  const connection = await fakeQDash(t);
  const tool = extensionTools().get("qdash_build_qcal_evidence");
  const result = await tool.execute("c1", { ...connection, taskId: TASK_ID, maxFigures: 2 });
  assert.deepEqual(result.details.figureIndices, [0, 1]);
  assert.equal(result.content.filter((block) => block.type === "image").length, 2);

  const second = await hydrate({ task_id: TASK_ID, figure_index: 1 }, [result]);
  assert.deepEqual(second.args.images, [{ data: FIGURES["/fig/raw.png"].toString("base64"), mimeType: "image/png" }]);
});
