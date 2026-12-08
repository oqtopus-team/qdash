import assert from "node:assert/strict";
import { mkdtempSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import {
  ensureRuntimeTokenFile,
  hasBearerToken,
  readJsonBody,
  RequestError,
  runtimeToken,
} from "../src/server/http.ts";

async function* chunks(...values) {
  for (const value of values) yield Buffer.from(value);
}

test("readJsonBody parses a body split across chunks", async () => {
  assert.deepEqual(await readJsonBody(chunks('{"ok":', "true}"), 100), { ok: true });
});

test("readJsonBody rejects malformed JSON without exposing parser details", async () => {
  await assert.rejects(readJsonBody(chunks("{"), 100), (error) => {
    assert.ok(error instanceof RequestError);
    assert.equal(error.status, 400);
    assert.equal(error.message, "request body must be valid JSON");
    return true;
  });
});

test("readJsonBody rejects an oversized body while collecting chunks", async () => {
  await assert.rejects(readJsonBody(chunks("123", "456"), 5), (error) => {
    assert.ok(error instanceof RequestError);
    assert.equal(error.status, 413);
    return true;
  });
});

test("hasBearerToken requires the configured credential", () => {
  assert.equal(hasBearerToken(undefined, "secret"), false);
  assert.equal(hasBearerToken("Bearer wrong", "secret"), false);
  assert.equal(hasBearerToken("Bearer secret", undefined), false);
  assert.equal(hasBearerToken("Bearer secret", "secret"), true);
});


test("runtime credentials load from a file and fail closed when absent or empty", (t) => {
  const directory = mkdtempSync(join(tmpdir(), "runtime-auth-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const path = join(directory, "token");
  const env = { AGENT_RUNTIME_TOKEN_FILE: path };
  assert.throws(() => runtimeToken(env));
  writeFileSync(path, "generated-secret\n");
  assert.equal(runtimeToken(env), "generated-secret");
  assert.equal(hasBearerToken("Bearer generated-secret", runtimeToken(env)), true);
  assert.equal(hasBearerToken("Bearer wrong", runtimeToken(env)), false);
  writeFileSync(path, "\n");
  assert.equal(hasBearerToken("Bearer ", runtimeToken(env)), false);
  assert.equal(runtimeToken({}), undefined);
  assert.equal(runtimeToken({ ...env, AGENT_RUNTIME_TOKEN: "explicit" }), "explicit");
});

function withTokenDir(run) {
  const directory = mkdtempSync(join(tmpdir(), "agent-runtime-token-"));
  try {
    run(directory, join(directory, "token"));
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
}

test("ensureRuntimeTokenFile creates a read-only random secret when the file is missing", () => {
  withTokenDir((directory, path) => {
    ensureRuntimeTokenFile({ AGENT_RUNTIME_TOKEN_FILE: path });

    const token = readFileSync(path, "utf8");
    assert.match(token, /^[0-9a-f]{64}$/);
    assert.equal(statSync(path).mode & 0o777, 0o400);
    assert.deepEqual(readdirSync(directory), ["token"]);
    assert.equal(runtimeToken({ AGENT_RUNTIME_TOKEN_FILE: path }), token);
  });
});

test("ensureRuntimeTokenFile keeps an existing secret", () => {
  withTokenDir((_directory, path) => {
    writeFileSync(path, "existing-secret\n");

    ensureRuntimeTokenFile({ AGENT_RUNTIME_TOKEN_FILE: path });

    assert.equal(readFileSync(path, "utf8"), "existing-secret\n");
  });
});

test("ensureRuntimeTokenFile refuses an empty secret file", () => {
  withTokenDir((_directory, path) => {
    writeFileSync(path, "\n");

    assert.throws(() => ensureRuntimeTokenFile({ AGENT_RUNTIME_TOKEN_FILE: path }), {
      message: "Runtime credential file is empty",
    });
  });
});

test("ensureRuntimeTokenFile writes nothing with an explicit token or no file path", () => {
  withTokenDir((directory, path) => {
    ensureRuntimeTokenFile({ AGENT_RUNTIME_TOKEN: "explicit", AGENT_RUNTIME_TOKEN_FILE: path });
    ensureRuntimeTokenFile({ AGENT_RUNTIME_TOKEN_FILE: "" });
    ensureRuntimeTokenFile({});

    assert.deepEqual(readdirSync(directory), []);
  });
});
