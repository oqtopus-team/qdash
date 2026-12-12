import { describe, expect, it } from "vite-plus/test";

import {
  buildChatModelOptions,
  buildEvaluationModelOptions,
  evaluationModelIdentityOfKey,
  hasNoChatModel,
  hasNoEvaluationModel,
  resolveChatModelOption,
  resolveEvaluationModelOption,
} from "../agentModels";

describe("buildChatModelOptions", () => {
  const qwen = { provider: "openai-compatible-chat", name: "qwen", reasoning_effort: "low" };
  const kimi = { provider: "openai-compatible-chat", name: "kimi" };

  it("labels the default with the model it resolves to and keys the rest by identity", () => {
    const options = buildChatModelOptions({ chat_models: [qwen, kimi, qwen], model: qwen });
    expect(options.map(({ key, label, model }) => ({ key, label, model }))).toEqual([
      { key: "default", label: "qwen", model: null },
      { key: "model:openai-compatible-chat:kimi", label: "kimi", model: kimi },
    ]);
    expect(options[0]).toMatchObject({ resolvedModel: qwen, reasoningEffort: "low" });
  });

  it("offers only the default before the config loads", () => {
    expect(buildChatModelOptions(null)).toEqual([
      expect.objectContaining({ key: "default", label: "Configured default", model: null }),
    ]);
  });

  it("tells a config without any available chat model from one still loading", () => {
    const none = buildChatModelOptions({ chat_models: [], model: null });
    expect(none).toEqual([
      expect.objectContaining({ key: "default", label: "No chat model available", model: null }),
    ]);
    expect(hasNoChatModel(none)).toBe(true);
    expect(hasNoChatModel(buildChatModelOptions({ chat_models: [qwen] }))).toBe(false);
    // A config without chat_models still offers its model.
    expect(hasNoChatModel(buildChatModelOptions({ model: qwen }))).toBe(false);
  });

  it("resolves a removed choice to the default", () => {
    const options = buildChatModelOptions({ chat_models: [qwen] });
    expect(resolveChatModelOption(options, "model:openai-compatible-chat:kimi").key).toBe(
      "default",
    );
  });
});

describe("buildEvaluationModelOptions", () => {
  const ising = { provider: "openai-compatible-evaluation", name: "ising" };
  const qwen = { provider: "openai-compatible-chat", name: "qwen", reasoning_effort: "medium" };

  it("puts the first available model behind the default and removes invalid or duplicates", () => {
    const options = buildEvaluationModelOptions({
      evaluation_models: [ising, qwen, ising, { provider: "missing-name" }],
    });
    expect(options).toEqual([
      {
        key: "default",
        label: "ising",
        model: null,
        isConfiguredDefault: true,
        resolvedModel: ising,
        reasoningEffort: null,
      },
      {
        key: "model:openai-compatible-chat:qwen",
        label: "qwen",
        model: qwen,
        resolvedModel: qwen,
        reasoningEffort: "medium",
      },
    ]);
  });

  it("keeps a choice by identity when the config is reordered", () => {
    const options = buildEvaluationModelOptions({ evaluation_models: [qwen, ising] });
    const chosen = resolveEvaluationModelOption(
      options,
      "model:openai-compatible-evaluation:ising",
    );
    expect(chosen.resolvedModel).toEqual(ising);
    expect(evaluationModelIdentityOfKey(chosen.key)).toBe("openai-compatible-evaluation:ising");
    expect(evaluationModelIdentityOfKey("default")).toBeNull();
  });

  it("resolves an unavailable choice to the default and tells none from loading", () => {
    const options = buildEvaluationModelOptions({ evaluation_models: [qwen] });
    expect(resolveEvaluationModelOption(options, "model:google:gemini-4-neon").key).toBe("default");
    expect(hasNoEvaluationModel(options)).toBe(false);

    const none = buildEvaluationModelOptions({ evaluation_models: [] });
    expect(none).toEqual([
      expect.objectContaining({ label: "No evaluation model available", resolvedModel: null }),
    ]);
    expect(hasNoEvaluationModel(none)).toBe(true);
    expect(buildEvaluationModelOptions(null)).toEqual([
      expect.objectContaining({ key: "default", label: "Configured default", model: null }),
    ]);
  });
});
