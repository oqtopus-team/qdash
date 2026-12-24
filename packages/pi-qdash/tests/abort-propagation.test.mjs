import assert from "node:assert/strict";
import test from "node:test";

import { QDash, QDashConfig } from "@oqtopus-team/qdash-sdk";

import {
  activeQDashAbortSignal,
  qdashRequestSignal,
  runInQDashConnectionScope,
  runWithQDashAbortSignal,
} from "../.test-dist/lib/connection/connection-scope.js";
import { QDashConnection } from "../.test-dist/lib/connection/qdash-connection.js";
import { collectQDashTools, runHeadlessQDashTool } from "../.test-dist/tools/register-tools.js";

/**
 * A connection whose requests wait until `release` answers them or their fetch signal aborts.
 * Each request is recorded with the signal the SDK handed to fetch.
 */
function hangingConnection() {
  const requests = [];
  const fetch = (input, init = {}) =>
    new Promise((resolve, reject) => {
      const url = new URL(new Request(input, init).url);
      const signal = init.signal;
      const entry = {
        path: url.pathname,
        signal,
        release: (body) =>
          resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } })),
      };
      requests.push(entry);
      if (signal?.aborted) return reject(signal.reason);
      signal?.addEventListener("abort", () => reject(signal.reason), { once: true });
    });
  const config = new QDashConfig({ baseUrl: "http://qdash.test", apiToken: "t", readAttempts: 3 });
  const qdash = new QDash(config, { fetch, env: {}, sleep: async () => {} });
  return { requests, connection: new QDashConnection(qdash) };
}

const waitFor = async (predicate) => {
  for (let i = 0; i < 200 && !predicate(); i += 1) await new Promise((resolve) => setTimeout(resolve, 1));
  assert.ok(predicate(), "condition never held");
};

test("runWithQDashAbortSignal follows the call and combines nested signals", async () => {
  assert.equal(activeQDashAbortSignal(), undefined);
  const outer = new AbortController();
  const inner = new AbortController();
  const explicit = new AbortController();
  await runWithQDashAbortSignal(outer.signal, async () => {
    assert.equal(activeQDashAbortSignal(), outer.signal);
    await Promise.resolve();
    assert.equal(activeQDashAbortSignal(), outer.signal);
    await runWithQDashAbortSignal(inner.signal, async () => {
      const combined = activeQDashAbortSignal();
      const request = qdashRequestSignal(explicit.signal);
      explicit.abort(new Error("explicit"));
      assert.equal(request.aborted, true);
      assert.equal(combined.aborted, false);
      outer.abort(new Error("outer"));
      assert.equal(combined.aborted, true);
    });
  });
  assert.equal(activeQDashAbortSignal(), undefined);
  // Without a signal the call runs unchanged and nothing is stored.
  assert.equal(
    runWithQDashAbortSignal(undefined, () => activeQDashAbortSignal()),
    undefined,
  );
});

test("aborting a headless call aborts its read in flight and sends no retry", async () => {
  const { requests, connection } = hangingConnection();
  const tool = collectQDashTools().get("qdash_list_chips");
  const controller = new AbortController();
  const call = runInQDashConnectionScope({ connect: async () => connection }, () =>
    runHeadlessQDashTool(tool, "c1", {}, { hostName: "test", signal: controller.signal }),
  );
  await waitFor(() => requests.length === 1);
  assert.equal(requests[0].path, "/chips");
  assert.equal(requests[0].signal.aborted, false);
  const reason = new Error("caller cancelled");
  controller.abort(reason);
  await assert.rejects(call, (error) => error === reason);
  assert.equal(requests[0].signal.aborted, true);
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(requests.length, 1, "an aborted read is never sent again");
});

test("concurrent headless calls keep independent signals", async () => {
  const first = hangingConnection();
  const second = hangingConnection();
  const tool = collectQDashTools().get("qdash_list_chips");
  const a = new AbortController();
  const b = new AbortController();
  const callA = runInQDashConnectionScope({ connect: async () => first.connection }, () =>
    runHeadlessQDashTool(tool, "a", {}, { hostName: "test", signal: a.signal }),
  );
  const callB = runInQDashConnectionScope({ connect: async () => second.connection }, () =>
    runHeadlessQDashTool(tool, "b", {}, { hostName: "test", signal: b.signal }),
  );
  await waitFor(() => first.requests.length === 1 && second.requests.length === 1);
  a.abort(new Error("a cancelled"));
  await assert.rejects(callA, /a cancelled/);
  assert.equal(first.requests[0].signal.aborted, true);
  assert.equal(second.requests[0].signal.aborted, false);
  second.requests[0].release({ chips: [{ chip_id: "B" }], total: 1 });
  const result = await callB;
  assert.deepEqual(
    result.details.data.chips.map((chip) => chip.chip_id),
    ["B"],
  );
});

test("the call's signal reaches qdash.fetch, combined with an explicit signal of a read", async () => {
  const { requests, connection } = hangingConnection();
  const scope = new AbortController();
  const raw = runWithQDashAbortSignal(scope.signal, () => connection.rawGet("/anything"));
  const figure = runWithQDashAbortSignal(scope.signal, () => connection.getExecutionFigure("a/b.png"));
  await waitFor(() => requests.length === 2);
  scope.abort(new Error("stop fetch"));
  await assert.rejects(raw, /stop fetch/);
  await assert.rejects(figure, /stop fetch/);
  assert.ok(requests.every((request) => request.signal.aborted));

  // An explicit signal (the waits pass one) still aborts the read inside a scope that is not aborted.
  const outer = new AbortController();
  const explicit = new AbortController();
  const read = runWithQDashAbortSignal(outer.signal, () => connection.getExecution("e1", explicit.signal));
  await waitFor(() => requests.length === 3);
  explicit.abort(new Error("explicit stop"));
  await assert.rejects(read, /explicit stop/);
  assert.equal(requests[2].signal.aborted, true);
  assert.equal(outer.signal.aborted, false);
});

test("a write in flight is aborted with the call", async () => {
  const { requests, connection } = hangingConnection();
  const controller = new AbortController();
  const write = runWithQDashAbortSignal(controller.signal, () => connection.validateMetricScript("def metric(): pass"));
  await waitFor(() => requests.length === 1);
  controller.abort(new Error("write cancelled"));
  await assert.rejects(write, /write cancelled/);
  assert.equal(requests[0].signal.aborted, true);
});
