import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { test } from "node:test";

import { parse } from "yaml";

import {
  AGENT_PROFILE_ENV,
  AgentProfileError,
  readAgentModelYaml,
  resolveAgentConfigPaths,
  resolveAgentModelFiles,
} from "../src/config/agent-profile.ts";
import {
  configureClassifierModels,
  readClassifierConfig,
} from "../src/config/classifier-models.ts";
import { loadLanguageConfig } from "../src/config/config.ts";
import {
  CONFIG_OVERRIDE_DIR_ENV,
  CONTAINER_CONFIG_ROOT,
  deepMerge,
  mergeYamlTexts,
  resolveConfigOverrideDir,
} from "../src/config/config-layers.ts";

const chat = (name) => `chat_models:\n  - provider: openai\n    name: ${name}\n`;
const evaluation = (name) => `evaluation_models:\n  - provider: openai\n    name: ${name}\n`;
const silent = () => {};

function write(path, content) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, content);
}

/** A bundled config root with default agent files, and an empty override root. */
function layers() {
  const root = mkdtempSync(join(tmpdir(), "config-layers-"));
  const base = join(root, "base");
  const override = join(root, "override");
  write(join(base, "agent", "config.yaml"), "response_language: ja\nthinking_language: en\n");
  write(join(base, "agent", "chat.yaml"), chat("base-chat"));
  write(join(base, "agent", "evaluation.yaml"), evaluation("base-eval"));
  mkdirSync(override, { recursive: true });
  return { root, base, override };
}

/** The model YAML the runtime builds models.json from, parsed. */
function models(env, base, override) {
  const paths = resolveAgentConfigPaths(env, base, silent, override);
  const yaml = readAgentModelYaml(
    resolveAgentModelFiles(env, paths.configPath, paths.overrideAgentDir),
  );
  return { chat: parse(yaml.chatYaml), evaluation: parse(yaml.evaluationYaml ?? "") };
}

test("the variable names the override dir", () => {
  const env = { [CONFIG_OVERRIDE_DIR_ENV]: "site-config" };
  assert.equal(resolveConfigOverrideDir(env, "/elsewhere"), resolve("site-config"));
});

test("a blank variable counts as unset", () => {
  const env = { [CONFIG_OVERRIDE_DIR_ENV]: "  " };
  assert.equal(resolveConfigOverrideDir(env, "/elsewhere"), undefined);
});

test("the container override dir is used only beside /app/config and when it exists", () => {
  const { override, root } = layers();
  assert.equal(resolveConfigOverrideDir({}, CONTAINER_CONFIG_ROOT, override), override);
  assert.equal(
    resolveConfigOverrideDir({}, CONTAINER_CONFIG_ROOT, join(root, "missing")),
    undefined,
  );
  assert.equal(resolveConfigOverrideDir({}, join(root, "base"), override), undefined);
});

test("deepMerge merges mappings and replaces lists and scalars", () => {
  assert.deepEqual(
    deepMerge({ a: { keep: 1, change: 2 }, list: [1, 2], s: "x" }, { a: { change: 3 }, list: [9] }),
    { a: { keep: 1, change: 3 }, list: [9], s: "x" },
  );
});

test("mergeYamlTexts keeps the bundled text without an override or with an empty one", () => {
  const base = "# bundled\nkey: value\n";
  assert.equal(mergeYamlTexts(base, undefined), base);
  assert.equal(mergeYamlTexts(base, ""), base);
  assert.equal(mergeYamlTexts(undefined, "key: site\n"), "key: site\n");
  assert.deepEqual(parse(mergeYamlTexts(base, "other: 1\n")), { key: "value", other: 1 });
});

test("without an override dir the paths carry no override", () => {
  const { base, override } = layers();
  const paths = resolveAgentConfigPaths({}, base, silent, undefined);
  assert.equal(paths.overrideAgentDir, undefined);
  assert.equal(paths.configOverridePath, undefined);
  assert.equal(paths.classifierOverridePath, undefined);
  // An override root without agent/ changes nothing either.
  assert.equal(resolveAgentConfigPaths({}, base, silent, override).overrideAgentDir, undefined);
  assert.deepEqual(models({}, base, override), {
    chat: { chat_models: [{ provider: "openai", name: "base-chat" }] },
    evaluation: { evaluation_models: [{ provider: "openai", name: "base-eval" }] },
  });
});

test("an override chat.yaml replaces only the chat models", () => {
  const { base, override } = layers();
  write(join(override, "agent", "chat.yaml"), chat("site-chat"));
  assert.deepEqual(models({}, base, override), {
    chat: { chat_models: [{ provider: "openai", name: "site-chat" }] },
    evaluation: { evaluation_models: [{ provider: "openai", name: "base-eval" }] },
  });
});

test("the override config.yaml is deep-merged into the language settings", () => {
  const { base, override } = layers();
  write(join(override, "agent", "config.yaml"), "response_language: en\n");
  const paths = resolveAgentConfigPaths({}, base, silent, override);
  assert.equal(paths.configOverridePath, join(override, "agent", "config.yaml"));
  assert.deepEqual(loadLanguageConfig(paths.configPath, paths.configOverridePath), {
    responseLanguage: "en",
    thinkingLanguage: "en",
  });
});

test("a legacy copilot override dir is read", () => {
  const { base, override } = layers();
  write(join(override, "copilot", "chat.yaml"), chat("legacy-chat"));
  const warnings = [];
  const paths = resolveAgentConfigPaths({}, base, (m) => warnings.push(m), override);
  assert.equal(paths.overrideAgentDir, join(override, "copilot"));
  assert.match(warnings.join("\n"), /deprecated/);
});

test("AGENT_CONFIG_PATH disables the agent override but keeps the classifier override", () => {
  const { base, override, root } = layers();
  const explicit = join(root, "explicit", "config.yaml");
  write(explicit, "response_language: fr\n");
  write(join(override, "agent", "config.yaml"), "response_language: en\n");
  write(join(override, "agent", "classifier.yaml"), "classifier_models: []\n");
  const paths = resolveAgentConfigPaths({ AGENT_CONFIG_PATH: explicit }, base, silent, override);
  assert.equal(paths.configPath, explicit);
  assert.equal(paths.overrideAgentDir, undefined);
  assert.equal(paths.configOverridePath, undefined);
  assert.equal(paths.classifierOverridePath, join(override, "agent", "classifier.yaml"));
});

test("CHAT_CONFIG_PATH is used without the override chat.yaml", () => {
  const { base, override, root } = layers();
  const explicitChat = join(root, "explicit-chat.yaml");
  write(explicitChat, chat("explicit-chat"));
  write(join(override, "agent", "chat.yaml"), chat("site-chat"));
  write(join(override, "agent", "evaluation.yaml"), evaluation("site-eval"));
  assert.deepEqual(models({ CHAT_CONFIG_PATH: explicitChat }, base, override), {
    chat: { chat_models: [{ provider: "openai", name: "explicit-chat" }] },
    evaluation: { evaluation_models: [{ provider: "openai", name: "site-eval" }] },
  });
});

test("the override classifier.yaml is deep-merged over the bundled one", () => {
  const { base, override } = layers();
  write(
    join(base, "agent", "classifier.yaml"),
    "classifier_models:\n  - provider: openai\n    name: base\nlimit: 2\n",
  );
  write(join(override, "agent", "classifier.yaml"), "limit: 5\n");
  const paths = resolveAgentConfigPaths({}, base, silent, override);
  assert.deepEqual(
    parse(readClassifierConfig(paths.classifierPath, paths.classifierOverridePath)),
    {
      classifier_models: [{ provider: "openai", name: "base" }],
      limit: 5,
    },
  );
});

test("a classifier.yaml only in the override is read", () => {
  const { base, override } = layers();
  write(join(override, "agent", "classifier.yaml"), "classifier_models: []\n");
  const paths = resolveAgentConfigPaths({}, base, silent, override);
  assert.equal(
    readClassifierConfig(paths.classifierPath, paths.classifierOverridePath),
    "classifier_models: []\n",
  );
});

test("an invalid override classifier.yaml disables the classifiers instead of throwing", () => {
  const { base, override } = layers();
  write(
    join(base, "agent", "classifier.yaml"),
    "classifier_models:\n  - provider: openai\n    name: base\n",
  );
  write(join(override, "agent", "classifier.yaml"), "classifier_models: [unclosed\n");
  const paths = resolveAgentConfigPaths({}, base, silent, override);
  const errors = [];
  const runtime = {
    getProvider: () => undefined,
    registerNativeProvider: () => {},
    getModelOfType: () => ({}),
    hasConfiguredAuth: () => true,
  };
  const models = configureClassifierModels(
    () => readClassifierConfig(paths.classifierPath, paths.classifierOverridePath),
    runtime,
    {},
    { log: silent, warn: silent, error: (line) => errors.push(line) },
  );
  assert.deepEqual(models.declared, []);
  assert.ok(models.error);
  assert.match(errors.join("\n"), /classifier\.yaml ignored/);
});

test("a profile only in the override is read", () => {
  const { base, override } = layers();
  write(join(override, "agent", "profiles", "lab", "chat.yaml"), chat("lab-chat"));
  write(join(override, "agent", "profiles", "lab", "evaluation.yaml"), evaluation("lab-eval"));
  assert.deepEqual(models({ [AGENT_PROFILE_ENV]: "lab" }, base, override), {
    chat: { chat_models: [{ provider: "openai", name: "lab-chat" }] },
    evaluation: { evaluation_models: [{ provider: "openai", name: "lab-eval" }] },
  });
});

test("an override profile file replaces the bundled profile file", () => {
  const { base, override } = layers();
  write(join(base, "agent", "profiles", "lab", "chat.yaml"), chat("base-lab-chat"));
  write(join(base, "agent", "profiles", "lab", "evaluation.yaml"), evaluation("base-lab-eval"));
  write(join(override, "agent", "profiles", "lab", "chat.yaml"), chat("site-lab-chat"));
  const env = { [AGENT_PROFILE_ENV]: "lab" };
  const paths = resolveAgentConfigPaths(env, base, silent, override);
  const files = resolveAgentModelFiles(env, paths.configPath, paths.overrideAgentDir);
  assert.equal(files.chatOverridePath, join(override, "agent", "profiles", "lab", "chat.yaml"));
  assert.equal(files.evaluationOverridePath, undefined);
  assert.deepEqual(models(env, base, override), {
    chat: { chat_models: [{ provider: "openai", name: "site-lab-chat" }] },
    evaluation: { evaluation_models: [{ provider: "openai", name: "base-lab-eval" }] },
  });
});

test("an invalid override profile file is refused", () => {
  const { base, override } = layers();
  write(join(base, "agent", "profiles", "lab", "chat.yaml"), chat("base-lab-chat"));
  write(join(base, "agent", "profiles", "lab", "evaluation.yaml"), evaluation("base-lab-eval"));
  write(join(override, "agent", "profiles", "lab", "chat.yaml"), "chat_models: []\n");
  assert.throws(
    () => models({ [AGENT_PROFILE_ENV]: "lab" }, base, override),
    (error) => error instanceof AgentProfileError && /at least one model/.test(error.message),
  );
});

test("a profile file missing from every layer is refused", () => {
  const { base, override } = layers();
  write(join(override, "agent", "profiles", "lab", "chat.yaml"), chat("lab-chat"));
  assert.throws(
    () => models({ [AGENT_PROFILE_ENV]: "lab" }, base, override),
    (error) => error instanceof AgentProfileError && /evaluation\.yaml/.test(error.message),
  );
});

test("a profile in no layer names both directories", () => {
  const { base, override } = layers();
  mkdirSync(join(override, "agent"), { recursive: true });
  assert.throws(
    () => models({ [AGENT_PROFILE_ENV]: "lab" }, base, override),
    (error) =>
      error instanceof AgentProfileError &&
      error.message.includes(join(base, "agent", "profiles", "lab")) &&
      error.message.includes(join(override, "agent", "profiles", "lab")),
  );
});
