import assert from "node:assert/strict";
import { test } from "node:test";

import { ownerUid, parseHello, UID_BASE, UID_SPAN, workspaceName } from "../sandbox/protocol.ts";
import {
  LEGACY_DEFAULT_SOCKET,
  sandboxConfigFromEnv,
  workspacePath,
} from "../src/workspace/sandbox-env.ts";

test("a hello is accepted only in the exact shape the relay sends", () => {
  const token = "0123456789abcdef0123456789abcdef";
  const hello = parseHello(JSON.stringify({ owner: "alice", argv: ["serve", "--token", token] }));
  assert.deepEqual(hello, { owner: "alice", argv: ["serve", "--token", token] });
  for (const bad of [
    "not json",
    "[]",
    JSON.stringify({ owner: "", argv: ["serve", "--token", token] }),
    JSON.stringify({ owner: "alice", argv: ["serve", "--token", "nothex"] }),
    JSON.stringify({ owner: "alice", argv: ["serve", "--token", token, "--extra"] }),
    JSON.stringify({ owner: "alice", argv: ["sh", "-c", token] }),
    JSON.stringify({ owner: "a".repeat(257), argv: ["serve", "--token", token] }),
  ]) {
    assert.equal(parseHello(bad), undefined, bad);
  }
});

test("workspace names are filename-safe, stable, and distinct for distinct ids", () => {
  assert.match(workspaceName("alice"), /^alice-[0-9a-f]{12}$/);
  assert.equal(workspaceName("alice"), workspaceName("alice"));
  assert.notEqual(workspaceName("alice"), workspaceName("alice "));
  assert.match(workspaceName("../etc/passwd"), /^_+etc_passwd-[0-9a-f]{12}$/);
  assert.match(workspaceName("x".repeat(100)), /^x{32}-[0-9a-f]{12}$/);
  assert.match(workspaceName("日本語"), /^_-[0-9a-f]{12}$/);
  assert.equal(
    workspacePath("/workspace", "alice", "s1"),
    `/workspace/${workspaceName("alice")}/${workspaceName("s1")}`,
  );
});

test("owner uids are stable and stay inside the reserved range", () => {
  const uid = ownerUid("alice");
  assert.equal(uid, ownerUid("alice"));
  assert.ok(uid >= UID_BASE && uid < UID_BASE + UID_SPAN);
  assert.notEqual(uid, ownerUid("bob"));
});

test("hash collisions get a different available uid and exhaustion fails closed", () => {
  const first = ownerUid("user79");
  assert.equal(first, ownerUid("user974"));
  assert.notEqual(first, ownerUid("user974", new Set([first])));
  const full = new Set(Array.from({ length: UID_SPAN }, (_, i) => UID_BASE + i));
  assert.throws(() => ownerUid("alice", full), /exhausted/);
});

test("the workspace is configured only when a Unix socket is set", () => {
  assert.equal(sandboxConfigFromEnv({}), undefined);
  assert.deepEqual(
    sandboxConfigFromEnv({ AGENT_SANDBOX_SOCKET: "/run/agent-sandbox/sandbox.sock" }),
    {
      socketPath: "/run/agent-sandbox/sandbox.sock",
      workspaceRoot: "/workspace",
    },
  );
  assert.equal(sandboxConfigFromEnv({ AGENT_EXEC_HOST: "old-tcp-host" }), undefined);
});

test("the socket path from before the agent-sandbox rename still reaches the workspace", () => {
  const socketOf = (env) => {
    const warnings = [];
    const config = sandboxConfigFromEnv(env, (message) => warnings.push(message));
    return { socket: config?.socketPath, warnings: warnings.length };
  };
  const current = "/run/agent-sandbox/sandbox.sock";
  // The old default is no longer mounted, so it means the new one, under either name.
  assert.deepEqual(socketOf({ AGENT_SANDBOX_SOCKET: LEGACY_DEFAULT_SOCKET }), {
    socket: current,
    warnings: 1,
  });
  assert.deepEqual(socketOf({ AGENT_EXEC_SOCKET: LEGACY_DEFAULT_SOCKET }), {
    socket: current,
    warnings: 1,
  });
  // Empty turns the workspace off, also when the legacy name holds a path.
  assert.deepEqual(socketOf({ AGENT_SANDBOX_SOCKET: "" }), { socket: undefined, warnings: 0 });
  assert.deepEqual(socketOf({ AGENT_SANDBOX_SOCKET: "", AGENT_EXEC_SOCKET: current }), {
    socket: undefined,
    warnings: 0,
  });
  assert.deepEqual(socketOf({ AGENT_EXEC_SOCKET: "" }), { socket: undefined, warnings: 0 });
  // A custom path is used as given, and the current name wins over the legacy one.
  assert.deepEqual(socketOf({ AGENT_SANDBOX_SOCKET: "/tmp/custom.sock" }), {
    socket: "/tmp/custom.sock",
    warnings: 0,
  });
  assert.deepEqual(socketOf({ AGENT_EXEC_SOCKET: "/tmp/legacy.sock" }).socket, "/tmp/legacy.sock");
  assert.equal(
    socketOf({ AGENT_SANDBOX_SOCKET: "/tmp/custom.sock", AGENT_EXEC_SOCKET: "/tmp/legacy.sock" })
      .socket,
    "/tmp/custom.sock",
  );
});
