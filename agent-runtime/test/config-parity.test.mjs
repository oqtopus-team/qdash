import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { parse } from "yaml";

import {
  readAgentModelYaml,
  resolveAgentConfigPaths,
  resolveAgentModelFiles,
} from "../src/config/agent-profile.ts";
import { loadLanguageConfig } from "../src/config/config.ts";
import { deepMerge, mergeYamlTexts, readFileIfExists } from "../src/config/config-layers.ts";

// The cases tests/infra/test_agent_config_parity.py checks against ConfigLoader too.
const FIXTURES = fileURLToPath(new URL("../../tests/fixtures/config_parity/", import.meta.url));
const CASES = JSON.parse(readFileSync(join(FIXTURES, "cases.json"), "utf8"));
const silent = () => {};

/** What this runtime should load: `runtime_expected` where the API differs on purpose. */
function expectedFor(testCase) {
  return "runtime_expected" in testCase ? testCase.runtime_expected : testCase.expected;
}

function caseEnv(testCase) {
  return Object.fromEntries(
    Object.entries(testCase.env).map(([name, value]) => [
      name,
      value.replaceAll("{fixtures}", FIXTURES.replace(/\/$/, "")),
    ]),
  );
}

/**
 * The variables the documents may reference; each case starts with all of them unset,
 * as in the Python test's SELECTION_ENVS, so both runtimes see the same environment.
 */
const DOCUMENT_ENVS = [
  "QDASH_PARITY_HOST",
  "QDASH_PARITY_UNSET",
  ...CASES.documents.flatMap((testCase) => Object.keys(testCase.env)),
];

/** Run `fn` with `env` in process.env and every DOCUMENT_ENVS name not in it unset. */
function withProcessEnv(env, fn) {
  const saved = new Map(DOCUMENT_ENVS.map((name) => [name, process.env[name]]));
  try {
    for (const name of DOCUMENT_ENVS) delete process.env[name];
    Object.assign(process.env, env);
    return fn();
  } finally {
    for (const [name, value] of saved) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
  }
}

/** A YAML text parsed as ConfigLoader returns an absent document: an empty mapping. */
function parseDocument(text) {
  return text === undefined ? {} : (parse(text) ?? {});
}

for (const testCase of CASES.documents) {
  test(`override document ${testCase.name} merges as ConfigLoader does`, () => {
    const dir = join(FIXTURES, "documents", testCase.name);
    const merged = withProcessEnv(caseEnv(testCase), () =>
      parseDocument(
        mergeYamlTexts(
          readFileIfExists(join(dir, "base.yaml")),
          readFileIfExists(join(dir, "override.yaml")),
        ),
      ),
    );
    assert.deepEqual(merged, expectedFor(testCase));
  });
}

for (const testCase of CASES.agent) {
  test(`agent layers ${testCase.name} resolve as ConfigLoader.load_agent does`, () => {
    const env = caseEnv(testCase);
    const overrideRoot = testCase.override === null ? undefined : join(FIXTURES, testCase.override);
    const paths = resolveAgentConfigPaths(env, join(FIXTURES, testCase.base), silent, overrideRoot);
    const models = readAgentModelYaml(
      resolveAgentModelFiles(env, paths.configPath, paths.overrideAgentDir),
    );
    const config = parseDocument(
      mergeYamlTexts(
        readFileIfExists(paths.configPath),
        readFileIfExists(paths.configOverridePath),
      ),
    );
    const agent = deepMerge(
      deepMerge(config, parseDocument(models.chatYaml)),
      parseDocument(models.evaluationYaml),
    );
    const expected = expectedFor(testCase);
    assert.deepEqual(agent, expected);
    assert.deepEqual(loadLanguageConfig(paths.configPath, paths.configOverridePath), {
      responseLanguage: expected.response_language ?? "en",
      thinkingLanguage: expected.thinking_language ?? "en",
    });
  });
}
