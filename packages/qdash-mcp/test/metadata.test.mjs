import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { safeClientName, safeToolName, safeVersion } from "../src/metadata.ts";
import { createToolCallTelemetry } from "../src/telemetry.ts";
import { isVersion, revisionVersion } from "../src/version.ts";

// QDash applies the same rules before it stores a report (tests/qdash/api/routers/test_mcp_usage.py).
const CASES = JSON.parse(
  readFileSync(new URL("./fixtures/usage-metadata-cases.json", import.meta.url), "utf8"),
);
const same = (text) => text;
const FACTS = { tool: "qdash_list_chips", durationMs: 1, responseBytes: 2, truncated: false };

/** The log line and the reported call of one call. */
function recorded(facts, clientName, scrub = same) {
  const lines = [];
  const events = [];
  const telemetry = createToolCallTelemetry({
    log: (line) => lines.push(line),
    scrub,
    clientName: () => clientName,
    session: true,
    usage: { record: (event, { clientName: client }) => events.push({ event, client }) },
  });
  telemetry.call(facts, { projectId: "p" });
  assert.deepEqual([lines.length, events.length], [1, 1]);
  return { line: lines[0], ...events[0] };
}

test("a client's name is logged and reported only as a product's name and version", () => {
  for (const { input, stored } of CASES.client_name) {
    assert.equal(safeClientName(input, same) ?? null, stored, input);
    const { line, client } = recorded(FACTS, input);
    assert.equal(client ?? null, stored, input);
    assert.equal(JSON.parse(line).client_name ?? null, stored, input);
    if (stored === null && input.trim()) assert.ok(!line.includes(input), input);
  }
  assert.equal(safeClientName(undefined, same), undefined);
});

test("a name that holds the caller's own secret is left out whole", () => {
  const scrub = (text) => text.replaceAll("opaque", "[redacted]");
  const { line, client } = recorded(FACTS, "agent-opaque/1", scrub);
  assert.equal(client, undefined);
  assert.doesNotMatch(line, /agent|opaque/);
});

test("a tool's name is logged and reported only in the form of one", () => {
  for (const { input, stored } of CASES.tool) {
    assert.equal(safeToolName(input), stored, input);
    const { line, event } = recorded({ ...FACTS, tool: input }, "codex");
    assert.deepEqual([event.tool, JSON.parse(line).tool], [stored, stored], input);
  }
});

test("a version is reported only in the form of one", () => {
  for (const { input, stored } of CASES.mcp_version)
    assert.equal(safeVersion(input), stored, input);
  // The API's own pattern and limit, which a report must meet to be counted.
  const schemas = JSON.parse(
    readFileSync(new URL("../../../docs/oas/openapi.json", import.meta.url), "utf8"),
  ).components.schemas;
  const { pattern, maxLength } = schemas.McpUsageEventsCreate.properties.mcp_version;
  const accepted = new RegExp(pattern);
  for (const { stored } of CASES.mcp_version) assert.match(stored, accepted);
  for (const version of ["1.0.0-" + "a.".repeat(40), "x".repeat(65), "", "1.0.0-a_b"]) {
    assert.match(safeVersion(version), accepted);
    assert.ok(safeVersion(version).length <= maxLength);
  }
});

test("no binary is built with a version its reports could not carry", () => {
  assert.ok(["1.2.3-rc.1+build.1", "v1.13.0", "dev"].every(isVersion));
  const long = `1.0.0-${"a.".repeat(28)}aa`;
  assert.equal(long.length, 64);
  assert.equal(isVersion(long), true);
  for (const script of [
    "../scripts/build-binary.ts",
    "../../../agent-runtime/scripts/build-binary.ts",
  ]) {
    for (const version of [
      `${long}a`,
      "a1b2c3d4",
      "1.13",
      "01.2.3",
      "1.2.3-..",
      "1.2.3-rc.01",
      "1.2.3\u0662",
    ]) {
      const build = spawnSync(
        process.execPath,
        [fileURLToPath(new URL(script, import.meta.url)), "--version", version],
        { encoding: "utf8" },
      );
      assert.equal(build.status, 1, version);
      assert.match(build.stderr, /build-binary: invalid version/);
    }
  }
});

test("checkout versions preserve only a valid short revision and tracked dirty state", () => {
  for (const length of [40, 64]) {
    const sha = "12345678" + "a".repeat(length - 8);
    assert.equal(safeVersion(revisionVersion(sha)), "0.0.0+g12345678");
    assert.equal(safeVersion(revisionVersion(sha, true)), "0.0.0+g12345678.dirty");
  }
  for (const value of ["", "main", "abc12345", "x".repeat(40), "a".repeat(40) + "/ref"])
    assert.equal(revisionVersion(value), "dev");
});
