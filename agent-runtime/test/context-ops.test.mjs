import assert from "node:assert/strict";
import { test } from "node:test";

import { BACKGROUND_CONTEXT as context } from "@earendil-works/chord/context";
import { fauxAssistantMessage, fauxProvider, fauxText, fauxToolCall } from "@earendil-works/pi-ai";
import { createModels } from "@earendil-works/pi-ai/models";
import {
  CompactionEntry,
  createRegistry,
  defineExtension,
  defineTool,
  Harness,
  MemoryStorage,
} from "@earendil-works/pi-durable";
import { Type } from "typebox";

import { buildCompactionExtension } from "../src/chat/compaction.ts";
import {
  compactConversation,
  ContextOpError,
  emptySnapshot,
  parseHandoff,
  readContextSnapshot,
  writeHandoff,
} from "../src/chat/context-ops.ts";

// Every model is an injected faux provider: no request leaves the process.
const WINDOW = 64_000;
const FILLER = "T1 and T2 of qubit Q12 on chip 64Qv3, read from the metrics. ".repeat(40);

function requestKind(ctx) {
  const first = ctx.messages[0];
  const system = first?.role === "system" ? String(first.content) : "";
  if (system.startsWith("You are a context summarization assistant.")) return "summary";
  if (system.startsWith("You write handoff briefs.")) return "handoff";
  return "chat";
}

function lastUserText(ctx) {
  const message = ctx.messages.filter((m) => m.role === "user").at(-1);
  if (!message) return "";
  return typeof message.content === "string"
    ? message.content
    : message.content.map((b) => b.text ?? "").join("");
}

async function openChat({
  handoff = () => fauxAssistantMessage(fauxText("Title: T\n\n## Goal")),
} = {}) {
  const faux = fauxProvider({
    tokensPerSecond: 0,
    models: [{ id: "local-qwen", contextWindow: WINDOW, maxTokens: 4_096 }],
  });
  const models = createModels();
  models.setProvider(faux.provider);
  const model = faux.getModel();
  const calls = { chat: 0, summary: 0, handoff: 0, requests: [] };
  const askTool = defineTool({
    name: "ask_user",
    description: "Asks the user (test)",
    parameters: Type.Object({ question: Type.String() }),
    execute: async () => ({ output: [{ type: "text", text: "waiting for the user" }] }),
  });
  faux.setResponses(
    Array.from({ length: 50 }, () => (ctx, options) => {
      const kind = requestKind(ctx);
      calls[kind]++;
      calls.requests.push({ kind, ctx, options });
      if (kind === "summary") return fauxAssistantMessage(fauxText("## Goal\n- Compare T1 on Q12"));
      if (kind === "handoff") return handoff(ctx, options);
      const user = lastUserText(ctx);
      if (ctx.messages.at(-1)?.role === "user" && user.startsWith("ASK")) {
        return fauxAssistantMessage(
          [fauxToolCall("ask_user", { question: "Which qubit?" }, { id: "a1" })],
          { stopReason: "toolUse" },
        );
      }
      if (user === "hi") return fauxAssistantMessage(fauxText("hello"));
      return fauxAssistantMessage(fauxText(`Answer ${calls.chat}: ${FILLER}`));
    }),
  );
  const registry = createRegistry();
  registry.install(defineExtension({ name: "t", tools: [askTool] }));
  registry.install(buildCompactionExtension({ log: () => {} }));
  const harness = await Harness.open(
    new MemoryStorage(),
    {
      models,
      registry,
      settings: {
        retry: { enabled: false },
        compaction: {
          enabled: true,
          reserveTokens: 16_000,
          keepRecentTokens: 500,
          backgroundTokens: 0,
        },
      },
    },
    context,
  );
  const ref = { provider: model.provider, modelId: model.id };
  const conversation = await harness.root(context, { agent: { model: ref } });
  const lookup = (r) => models.getModel(r.provider, r.modelId);
  return { harness, conversation, models, model, ref, calls, lookup };
}

async function turn(conversation, content) {
  const submission = await conversation.submit({ type: "input", content }, context);
  return submission.wait(context);
}

test("the snapshot of a new conversation is empty and names the fallback model's window", async () => {
  const chat = await openChat();
  try {
    const snapshot = await readContextSnapshot(chat.conversation, chat.lookup, undefined, context);
    assert.equal(snapshot.estimated_tokens, 0);
    assert.equal(snapshot.active_message_count, 0);
    assert.equal(snapshot.compaction_count, 0);
    assert.equal(snapshot.latest_compaction, null);
    assert.equal(snapshot.context_window, WINDOW);
    assert.deepEqual(snapshot.model, { provider: chat.ref.provider, name: chat.ref.modelId });
    assert.deepEqual(emptySnapshot(chat.ref, chat.lookup), {
      ...snapshot,
      utilization: 0,
    });
    assert.equal(emptySnapshot(undefined, chat.lookup).context_window, null);
  } finally {
    await chat.harness.close(context);
  }
});

test("a manual compaction summarizes with the user's focus and the snapshot shows it", async () => {
  const chat = await openChat();
  try {
    for (const q of ["Q1", "Q2", "Q3"]) {
      assert.equal((await turn(chat.conversation, `${q} ${FILLER}`)).status, "done");
    }
    const before = await readContextSnapshot(chat.conversation, chat.lookup, undefined, context);
    assert.equal(before.active_message_count, 6);
    assert.ok(before.estimated_tokens > 0);
    assert.equal(
      before.utilization,
      Math.round((before.estimated_tokens / WINDOW) * 10_000) / 10_000,
    );

    const result = await compactConversation(
      chat.harness,
      chat.conversation,
      "keep the qubit IDs",
      context,
    );
    assert.equal(result.compacted, true);
    assert.equal(result.summary, "## Goal\n- Compare T1 on Q12");
    const summaryRequest = chat.calls.requests.find((r) => r.kind === "summary");
    assert.match(lastUserText(summaryRequest.ctx), /Additional focus: keep the qubit IDs/);
    assert.equal(summaryRequest.options?.reasoning, undefined);

    const after = await readContextSnapshot(chat.conversation, chat.lookup, undefined, context);
    assert.equal(after.compaction_count, 1);
    assert.equal(after.latest_compaction.summary, "## Goal\n- Compare T1 on Q12");
    assert.match(after.latest_compaction.entry_id, /^[0-9]+$/);
    assert.match(after.latest_compaction.first_kept_entry_id, /^[0-9]+$/);
    assert.ok(
      Number(after.latest_compaction.first_kept_entry_id) <=
        Number(after.latest_compaction.entry_id),
    );
    assert.equal(typeof after.latest_compaction.created_at, "number");
    assert.ok(after.active_message_count < before.active_message_count);
    assert.ok(after.estimated_tokens < before.estimated_tokens);
    // No run started: the conversation stays idle after the summary is placed.
    assert.equal(chat.calls.chat, 3);
  } finally {
    await chat.harness.close(context);
  }
});

test("a short conversation has nothing to compact", async () => {
  const chat = await openChat();
  try {
    assert.equal((await turn(chat.conversation, "hi")).status, "done");
    const result = await compactConversation(chat.harness, chat.conversation, undefined, context);
    assert.equal(result.compacted, false);
    assert.equal(result.summary, null);
    assert.equal(chat.calls.summary, 0);
  } finally {
    await chat.harness.close(context);
  }
});

test("a conversation waiting for the user's answer is not compacted", async () => {
  const chat = await openChat();
  try {
    await turn(chat.conversation, `Q1 ${FILLER}`);
    await turn(chat.conversation, "ASK which qubit");
    await assert.rejects(
      compactConversation(chat.harness, chat.conversation, undefined, context),
      (error) => error instanceof ContextOpError && error.reason === "awaiting_user",
    );
    const entries = (await chat.conversation.entries({}, 1000, undefined, context)).items;
    assert.equal(entries.filter((e) => CompactionEntry.is(e)).length, 0);
  } finally {
    await chat.harness.close(context);
  }
});

test("a handoff asks the model once with thinking off and writes nothing to the source", async () => {
  const chat = await openChat({
    handoff: () =>
      fauxAssistantMessage(
        fauxText("Title: Compare T1 on Q12\n\n## Goal\n- Compare T1 of Q12\n## Next Steps\n- Plot"),
      ),
  });
  try {
    await turn(chat.conversation, `Q1 ${FILLER}`);
    const entriesBefore = (await chat.conversation.entries({}, 1000, undefined, context)).items;
    const brief = await writeHandoff(
      chat.conversation,
      chat.models,
      undefined,
      "plot the trend",
      context,
    );
    assert.equal(brief.title, "Compare T1 on Q12");
    assert.equal(brief.prompt, "## Goal\n- Compare T1 of Q12\n## Next Steps\n- Plot");
    assert.equal(chat.calls.handoff, 1);
    const request = chat.calls.requests.find((r) => r.kind === "handoff");
    assert.equal(request.options?.reasoning, undefined);
    assert.match(lastUserText(request.ctx), /The new chat should focus on: plot the trend/);
    assert.match(lastUserText(request.ctx), /\[User\]: Q1/);
    const entriesAfter = (await chat.conversation.entries({}, 1000, undefined, context)).items;
    assert.equal(entriesAfter.length, entriesBefore.length);
  } finally {
    await chat.harness.close(context);
  }
});

/** A conversation over fixed `messages` and a model whose replies `requests` records. */
function fixedChat(messages) {
  const ref = { provider: "faux", modelId: "small" };
  const requests = [];
  const conversation = {
    id: 1,
    context: async () => ({ messages }),
    commit: async (body) => body({ doc: async () => ({ model: ref }) }),
  };
  const models = {
    getModel: () => ({ contextWindow: 16_000, maxTokens: 2_048 }),
    completeSimple: async (_model, request) => {
      requests.push(request);
      return {
        role: "assistant",
        content: [{ type: "text", text: "Title: Recent work\n\n## Goal\n- Continue" }],
        stopReason: "stop",
      };
    },
  };
  return { conversation, models, requests };
}

const userMessage = (text) => ({ role: "user", content: text, timestamp: 0 });
const assistantMessage = (text) => ({
  role: "assistant",
  content: [{ type: "text", text }],
  stopReason: "stop",
  timestamp: 0,
});

test("a handoff over its budget drops old messages and keeps the first one when it fits", async () => {
  const recent = Array.from({ length: 40 }, (_, i) =>
    i % 2 ? assistantMessage(`A${i} ${FILLER}`) : userMessage(`Q${i} ${FILLER}`),
  );
  const chat = fixedChat([userMessage("FIRST summary of Q12"), ...recent]);
  const brief = await writeHandoff(chat.conversation, chat.models, undefined, undefined, context);
  assert.equal(brief.title, "Recent work");
  const source = chat.requests[0].messages[0].content[0].text;
  assert.match(source, /\[User\]: FIRST summary of Q12/);
  assert.doesNotMatch(source, /\[User\]: Q0 /);
  assert.match(source, /\[Assistant\]: A39 /);
});

test("a handoff drops a first message too large on its own and hands off recent work", async () => {
  const huge = userMessage(`FIRST ${"x".repeat(200_000)}`);
  const chat = fixedChat([huge, userMessage("Q1 plot T1"), assistantMessage("A1 plotted T1")]);
  const brief = await writeHandoff(chat.conversation, chat.models, undefined, undefined, context);
  assert.equal(brief.title, "Recent work");
  const source = chat.requests[0].messages[0].content[0].text;
  assert.doesNotMatch(source, /FIRST/);
  assert.match(source, /\[User\]: Q1 plot T1/);
  assert.match(source, /\[Assistant\]: A1 plotted T1/);
});

test("a handoff of an empty chat or a failed reply is refused", async () => {
  const chat = await openChat({
    handoff: () => fauxAssistantMessage([], { stopReason: "error", errorMessage: "HTTP 503" }),
  });
  try {
    await assert.rejects(
      writeHandoff(chat.conversation, chat.models, undefined, undefined, context),
      (error) => error instanceof ContextOpError && error.reason === "empty_conversation",
    );
    await turn(chat.conversation, "hello");
    await assert.rejects(
      writeHandoff(chat.conversation, chat.models, undefined, undefined, context),
      (error) => error instanceof ContextOpError && error.reason === "model_failed",
    );
  } finally {
    await chat.harness.close(context);
  }
});

test("parseHandoff takes the title line and falls back to the goal", () => {
  assert.deepEqual(parseHandoff("**Title:** Fit Q3\n\n## Goal\n- x", undefined), {
    title: "Fit Q3",
    prompt: "## Goal\n- x",
  });
  assert.deepEqual(parseHandoff("## Goal\n- x", "check T2"), {
    title: "check T2",
    prompt: "## Goal\n- x",
  });
  const long = parseHandoff(`Title: ${"word ".repeat(40)}\nbody`, undefined).title;
  assert.ok(long.length <= 81 && long.endsWith("…"));
});
