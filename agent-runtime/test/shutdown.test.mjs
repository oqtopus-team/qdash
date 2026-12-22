import assert from "node:assert/strict";
import { test } from "node:test";

import {
  DEFAULT_SHUTDOWN_GRACE_MS,
  gracefulShutdown,
  shutdownGraceMs,
} from "../src/server/shutdown.ts";

function fakeServer(events) {
  return {
    close: () => events.push("close"),
    closeAllConnections: () => events.push("closeAllConnections"),
  };
}

test("shutdown waits for open stores to close, then exits cleanly", async () => {
  const events = [];
  const holds = new Map([["a", {}]]);
  const forced = [];
  const shutdown = gracefulShutdown({
    server: fakeServer(events),
    holds,
    graceMs: 5_000,
    pollMs: 1,
    exit: (code) => events.push(`exit ${code}`),
    log: () => {},
    setForceTimer: (_callback, ms) => forced.push(ms),
  });

  assert.equal(shutdown.draining, false);
  const done = shutdown.shutdown("SIGTERM");
  assert.equal(shutdown.draining, true);
  await new Promise((resolve) => setTimeout(resolve, 10));
  // Still listening while the work drains.
  assert.deepEqual(events, []);
  holds.delete("a");
  await done;

  assert.deepEqual(events, ["close", "closeAllConnections", "exit 0"]);
  assert.deepEqual(forced, [7_000]);
});

test("shutdown waits for a store read without a hold, such as a handoff, to finish", async () => {
  const events = [];
  const readers = new Map([["owner/chat", 1]]);
  const shutdown = gracefulShutdown({
    server: fakeServer(events),
    holds: new Map(),
    readers,
    graceMs: 5_000,
    pollMs: 1,
    exit: (code) => events.push(`exit ${code}`),
    log: () => {},
    setForceTimer: () => {},
  });

  const done = shutdown.shutdown("SIGTERM");
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.deepEqual(events, []);
  readers.delete("owner/chat");
  await done;

  assert.deepEqual(events, ["close", "closeAllConnections", "exit 0"]);
});

test("shutdown exits after the grace period when a store stays open", async () => {
  const events = [];
  const logs = [];
  const shutdown = gracefulShutdown({
    server: fakeServer(events),
    holds: new Map([["stuck", {}]]),
    graceMs: 20,
    pollMs: 1,
    exit: (code) => events.push(`exit ${code}`),
    log: (message) => logs.push(message),
    setForceTimer: () => {},
  });

  await shutdown.shutdown("SIGINT");

  assert.deepEqual(events, ["close", "closeAllConnections", "exit 0"]);
  assert.ok(logs.some((line) => line.includes("still open")));
});

test("a second signal does not start a second shutdown", async () => {
  const events = [];
  const shutdown = gracefulShutdown({
    server: fakeServer(events),
    holds: new Map(),
    graceMs: 10,
    exit: (code) => events.push(`exit ${code}`),
    log: () => {},
    setForceTimer: () => {},
  });

  const first = shutdown.shutdown("SIGTERM");
  const second = shutdown.shutdown("SIGINT");
  await Promise.all([first, second]);

  assert.equal(first, second);
  assert.deepEqual(events, ["close", "closeAllConnections", "exit 0"]);
});

test("the force-exit timer exits with an error when the drain hangs", () => {
  const events = [];
  let force;
  gracefulShutdown({
    server: fakeServer(events),
    holds: new Map([["stuck", {}]]),
    graceMs: 60_000,
    exit: (code) => events.push(`exit ${code}`),
    log: () => {},
    setForceTimer: (callback) => {
      force = callback;
    },
  }).shutdown("SIGTERM");

  force();

  assert.deepEqual(events, ["exit 1"]);
});

test("the grace period falls back to the default when unset or invalid", () => {
  assert.equal(shutdownGraceMs(undefined), DEFAULT_SHUTDOWN_GRACE_MS);
  assert.equal(shutdownGraceMs(""), DEFAULT_SHUTDOWN_GRACE_MS);
  assert.equal(shutdownGraceMs("-1"), DEFAULT_SHUTDOWN_GRACE_MS);
  assert.equal(shutdownGraceMs("abc"), DEFAULT_SHUTDOWN_GRACE_MS);
  assert.equal(shutdownGraceMs("2500"), 2_500);
});

test("shutdown waits for a running evaluation that holds no store", async () => {
  const events = [];
  const load = { evaluating: 1 };
  const shutdown = gracefulShutdown({
    server: fakeServer(events),
    holds: new Map(),
    load,
    graceMs: 5_000,
    pollMs: 1,
    exit: (code) => events.push(`exit ${code}`),
    log: () => {},
    setForceTimer: () => {},
  });

  const done = shutdown.shutdown("SIGTERM");
  await new Promise((resolve) => setTimeout(resolve, 10));
  // Still listening while the work drains.
  assert.deepEqual(events, []);
  load.evaluating = 0;
  await done;

  assert.deepEqual(events, ["close", "closeAllConnections", "exit 0"]);
});

test("shutdown waits for remote MCP requests still being answered", async () => {
  const events = [];
  const remote = { active: 2 };
  const shutdown = gracefulShutdown({
    server: fakeServer(events),
    holds: new Map(),
    remote,
    graceMs: 5_000,
    pollMs: 1,
    exit: (code) => events.push(`exit ${code}`),
    log: () => {},
    setForceTimer: () => {},
  });

  const done = shutdown.shutdown("SIGTERM");
  await new Promise((resolve) => setTimeout(resolve, 10));
  // Still listening while the work drains.
  assert.deepEqual(events, []);
  remote.active = 0;
  await done;

  assert.deepEqual(events, ["close", "closeAllConnections", "exit 0"]);
});

test("shutdown drains remote MCP at once, stops listening after the drain, and ends sessions last", async () => {
  const events = [];
  const remote = {
    active: 0,
    drain: () => {
      events.push("remote.drain");
    },
    close: async () => {
      events.push("remote.close");
    },
  };
  const shutdown = gracefulShutdown({
    server: fakeServer(events),
    holds: new Map(),
    remote,
    graceMs: 5_000,
    pollMs: 1,
    exit: (code) => events.push(`exit ${code}`),
    log: () => {},
    setForceTimer: () => {},
  });

  await shutdown.shutdown("SIGTERM");

  assert.deepEqual(events, [
    "remote.drain",
    "close",
    "remote.close",
    "closeAllConnections",
    "exit 0",
  ]);
});

test("a failing remote MCP close does not stop the shutdown", async () => {
  const events = [];
  const shutdown = gracefulShutdown({
    server: fakeServer(events),
    holds: new Map(),
    remote: { active: 0, close: async () => Promise.reject(new Error("boom")) },
    graceMs: 5_000,
    pollMs: 1,
    exit: (code) => events.push(`exit ${code}`),
    log: () => {},
    setForceTimer: () => {},
  });

  await shutdown.shutdown("SIGTERM");

  assert.deepEqual(events, ["close", "closeAllConnections", "exit 0"]);
});

test("shutdown disposes process-wide resources after the connections end, before exiting", async () => {
  const events = [];
  const shutdown = gracefulShutdown({
    server: fakeServer(events),
    holds: new Map(),
    dispose: async () => {
      await new Promise((resolve) => setTimeout(resolve, 5));
      events.push("dispose");
    },
    graceMs: 5_000,
    pollMs: 1,
    exit: (code) => events.push(`exit ${code}`),
    log: () => {},
    setForceTimer: () => {},
  });

  await shutdown.shutdown("SIGTERM");

  assert.deepEqual(events, ["close", "closeAllConnections", "dispose", "exit 0"]);
});

test("a failing dispose is logged and does not stop the shutdown", async () => {
  const events = [];
  const logs = [];
  const shutdown = gracefulShutdown({
    server: fakeServer(events),
    holds: new Map(),
    dispose: async () => Promise.reject(new Error("boom")),
    graceMs: 5_000,
    pollMs: 1,
    exit: (code) => events.push(`exit ${code}`),
    log: (message) => logs.push(message),
    setForceTimer: () => {},
  });

  await shutdown.shutdown("SIGTERM");

  assert.deepEqual(events, ["close", "closeAllConnections", "exit 0"]);
  assert.ok(logs.some((line) => line.includes("cleanup failed") && line.includes("boom")));
});
