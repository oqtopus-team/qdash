import assert from "node:assert/strict";
import { test } from "node:test";

import { BACKGROUND_CONTEXT as context } from "@earendil-works/chord/context";
import { fauxAssistantMessage, fauxProvider, fauxText, fauxToolCall } from "@earendil-works/pi-ai";
import { createModels } from "@earendil-works/pi-ai/models";
import {
  AssistantEntry,
  createRegistry,
  defineExtension,
  defineTool,
  Harness,
  MemoryStorage,
} from "@earendil-works/pi-durable";
import { Type } from "typebox";

import { CHAT_QUEUE_SETTINGS } from "../src/chat/chat-control.ts";
import { sumTurnUsage, turnUsage } from "../src/chat/turn-usage.ts";

const assistant = (usage) => ({ model: [{ role: "assistant", content: [], usage }] });

test("turn usage sums every assistant message and keeps cache and cost only when reported", () => {
  const usage = sumTurnUsage([
    { model: [{ role: "user", content: "Diagnose e-1" }] },
    assistant({
      input: 1000,
      output: 200,
      cacheRead: 300,
      cacheWrite: 50,
      totalTokens: 1550,
      cost: { total: 0.012 },
    }),
    { model: [{ role: "toolResult", content: [], usage: { input: 999 } }] },
    assistant({
      input: 1500,
      output: 400,
      cacheRead: 1200,
      cacheWrite: 0,
      totalTokens: 3100,
      cost: { total: 0.02 },
    }),
  ]);
  assert.equal(usage.input_tokens, 2500);
  assert.equal(usage.output_tokens, 600);
  assert.equal(usage.cache_read_tokens, 1500);
  assert.equal(usage.cache_write_tokens, 50);
  assert.equal(usage.total_tokens, 4650);
  assert.ok(Math.abs(usage.cost_usd - 0.032) < 1e-9);

  assert.deepEqual(
    sumTurnUsage([
      assistant({
        input: 10,
        output: 5,
        cacheRead: 0,
        cacheWrite: 0,
        totalTokens: 15,
        cost: { total: 0 },
      }),
    ]),
    {
      input_tokens: 10,
      output_tokens: 5,
      total_tokens: 15,
    },
  );
});

test("a total the provider left out is the sum of its parts; nothing reported is no usage", () => {
  assert.equal(sumTurnUsage([assistant({ input: 7, output: 3 })]).total_tokens, 10);
  assert.equal(
    sumTurnUsage([
      assistant({
        input: 0,
        output: 0,
        cacheRead: 0,
        cacheWrite: 0,
        totalTokens: 0,
        cost: { total: 0 },
      }),
    ]),
    undefined,
  );
  assert.equal(
    sumTurnUsage([{ model: [{ role: "assistant", content: [] }] }, { model: undefined }]),
    undefined,
  );
  assert.equal(sumTurnUsage([]), undefined);
});

async function openChat() {
  const faux = fauxProvider({ tokensPerSecond: 0 });
  const models = createModels();
  models.setProvider(faux.provider);
  const model = faux.getModel();
  const registry = createRegistry();
  const tool = defineTool({
    name: "read_execution",
    description: "Reads an execution (test)",
    parameters: Type.Object({}),
    execute: async () => ({ output: [{ type: "text", text: "execution e-1: Q46 failed" }] }),
  });
  registry.install(defineExtension({ name: "test-tools", tools: [tool] }));
  const harness = await Harness.open(
    new MemoryStorage(),
    { models, registry, settings: { retry: { enabled: false }, ...CHAT_QUEUE_SETTINGS } },
    context,
  );
  const conversation = await harness.root(context, {
    agent: { model: { provider: model.provider, modelId: model.id } },
  });
  harness.resume();
  return { faux, harness, conversation };
}

test("a turn's usage covers its tool rounds and answer, not an earlier turn", async () => {
  const { faux, harness, conversation } = await openChat();
  faux.setResponses([
    fauxAssistantMessage(fauxText("Hello.")),
    fauxAssistantMessage([fauxToolCall("read_execution", {}, { id: "r1" })], {
      stopReason: "toolUse",
    }),
    fauxAssistantMessage(fauxText("Q46 has no qubit response.")),
  ]);
  try {
    const first = await (
      await conversation.submit({ type: "input", content: "Hi" }, context)
    ).wait(context);
    assert.equal(first.status, "done");

    const second = await (
      await conversation.submit({ type: "input", content: "Diagnose e-1" }, context)
    ).wait(context);
    assert.equal(second.status, "done");

    const entries = (await conversation.context(context)).entries;
    const turn = entries.slice(entries.findIndex((entry) => entry.id === second.entry) + 1);
    const answers = turn.filter((entry) => AssistantEntry.is(entry));
    assert.equal(answers.length, 2, "one tool round and the answer");
    const expected = answers.reduce((sum, entry) => sum + entry.model[0].usage.totalTokens, 0);
    assert.ok(expected > 0);

    const usage = await turnUsage(conversation, second.entry, second.answer, context);
    assert.equal(usage.total_tokens, expected);
    assert.equal(
      usage.input_tokens +
        usage.output_tokens +
        (usage.cache_read_tokens ?? 0) +
        (usage.cache_write_tokens ?? 0),
      expected,
    );

    // Without its own message (a continue), the turn began after the newest user input.
    assert.deepEqual(await turnUsage(conversation, undefined, second.answer, context), usage);
    // The first turn counts only its own answer.
    const firstAnswer = entries.find((entry) => entry.id === first.answer);
    assert.equal(
      (await turnUsage(conversation, first.entry, first.answer, context)).total_tokens,
      firstAnswer.model[0].usage.totalTokens,
    );
  } finally {
    await harness.close(context);
  }
});
