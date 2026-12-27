import assert from "node:assert/strict";
import { test } from "node:test";

import { summaryRequest } from "../src/chat/compaction.ts";
import { fakeModel } from "./helpers/runtime-process.mjs";

const TOOLS = [{ type: "function", function: { name: "read_skill", parameters: {} } }];

/** POST `body` as a chat completion; resolves to the streamed text and the names of tool calls. */
async function complete(model, body) {
  const answer = await fetch(`${model.baseUrl}/chat/completions`, {
    method: "POST",
    body: JSON.stringify({ model: "fake", stream: true, ...body }),
  });
  assert.equal(answer.status, 200);
  const deltas = [...(await answer.text()).matchAll(/^data: (\{.*)$/gm)].map(
    ([, data]) => JSON.parse(data).choices[0].delta,
  );
  return {
    text: deltas.map(({ content }) => content ?? "").join(""),
    calls: deltas.flatMap(({ tool_calls }) => tool_calls ?? []).map((call) => call.function.name),
  };
}

const chat = (text) => ({ messages: [{ role: "user", content: text }], tools: TOOLS });

function qdashSummary() {
  const { request } = summaryRequest("[User]: hi", 1_000, undefined, 0);
  const [{ role, content }] = request.messages;
  return {
    messages: [
      { role: "system", content: request.systemPrompt },
      { role, content },
    ],
  };
}

test("a compaction summary request beside a chat takes no turn and is recorded apart", async () => {
  const model = await fakeModel([
    { tools: [{ name: "read_skill", args: { name: "qdash" } }] },
    { content: "All done." },
  ]);
  try {
    assert.deepEqual((await complete(model, chat("first"))).calls, ["read_skill"]);
    // Before the second turn, as when the background compaction wins the race, and beside it.
    const early = await complete(model, qdashSummary());
    const [late, second] = await Promise.all([
      complete(model, qdashSummary()),
      complete(model, chat("second")),
    ]);
    for (const { text } of [early, late]) assert.match(text, /^## Goal\n/);
    assert.equal(second.text, "All done.");
    assert.deepEqual(
      model.requests.map(({ messages }) => messages[0].content),
      ["first", "second"],
    );
    assert.equal(model.summaryRequests.length, 2);
  } finally {
    await model.close();
  }
});

test("either summarizer mark identifies a summary, and a request with tools is a chat turn", async () => {
  const model = await fakeModel([{ content: "turn 1" }, { content: "turn 2" }]);
  const system = "You are a context summarization assistant. Your task is to read a conversation";
  const transcript = "<conversation>\n[User]: hi\n</conversation>\n\nSummarize it.";
  try {
    for (const messages of [
      [{ role: "system", content: system }],
      [{ role: "developer", content: [{ type: "text", text: system }] }],
      [{ role: "user", content: transcript }],
      [{ role: "user", content: [{ type: "text", text: transcript }] }],
    ]) {
      assert.match((await complete(model, { messages })).text, /^## Goal\n/);
    }
    assert.equal((await complete(model, chat(transcript))).text, "turn 1");
    const plain = { messages: [{ role: "user", content: "hi" }] };
    assert.equal((await complete(model, plain)).text, "turn 2");
    assert.equal(model.summaryRequests.length, 4);
    assert.equal(model.requests.length, 2);
  } finally {
    await model.close();
  }
});
