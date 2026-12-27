import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { agentConfigRoot, embeddedAgentConfig } from "../src/config/embedded-config.ts";

import { CONFIG_DIR } from "./helpers/runtime-process.mjs";

function withDirectory(run) {
  const directory = mkdtempSync(join(tmpdir(), "qdash-agent-config-"));
  try {
    run(directory);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
}

test("the default files are embedded, without any deployment's profile", () => {
  const files = embeddedAgentConfig();
  assert.deepEqual(Object.keys(files).sort(), [
    "chat.yaml",
    "classifier.yaml",
    "config.yaml",
    "evaluation.yaml",
  ]);
  assert.equal(files["chat.yaml"], readFileSync(join(CONFIG_DIR, "agent/chat.yaml"), "utf8"));
});

test("they stand in only for a configuration root without Agent files", () => {
  withDirectory((directory) => {
    const agentDir = join(directory, "pi");
    const files = { "chat.yaml": "chat_models: []\n" };
    assert.equal(agentConfigRoot(directory, agentDir, undefined), directory);

    const root = agentConfigRoot(directory, agentDir, files);
    const copy = join(root, "agent/chat.yaml");
    assert.equal(readFileSync(copy, "utf8"), files["chat.yaml"]);
    writeFileSync(copy, "stale: true\n");
    agentConfigRoot(directory, agentDir, files);
    assert.equal(readFileSync(copy, "utf8"), files["chat.yaml"], "the copy follows the version");
  });
  for (const name of ["agent", "copilot"]) {
    withDirectory((directory) => {
      mkdirSync(join(directory, name));
      assert.equal(agentConfigRoot(directory, join(directory, "pi"), { a: "b" }), directory);
      assert.ok(!existsSync(join(directory, "pi")));
    });
  }
});
