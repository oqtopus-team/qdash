import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { test } from "node:test";

// The server runs in its own process with a mocked runtime that delegates to a
// real SessionStores over SQLite stores in a temporary directory, with a
// scripted model: the routes, the store holds, and the store opens are real.
test(
  "context over HTTP: read beside a turn, compact only when idle, hand off without writing",
  { timeout: 90_000 },
  () => {
    const script = `
    import assert from "node:assert/strict";
    import { existsSync, mkdtempSync, rmSync } from "node:fs";
    import { once } from "node:events";
    import { Server } from "node:http";
    import { tmpdir } from "node:os";
    import { join } from "node:path";
    import { mock } from "bun:test";
    import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";
    import { fauxAssistantMessage, fauxProvider, fauxText, fauxToolCall } from "@earendil-works/pi-ai";
    import { createModels } from "@earendil-works/pi-ai/models";
    import { AssistantEntry, createRegistry, defineExtension, defineTool, Harness, ROOT_CONVERSATION_ID } from "@earendil-works/pi-durable";
    import { openNodeSqliteStorage } from "@earendil-works/pi-durable/storage/sqlite/node";
    import { Type } from "typebox";
    import { readSteerReceipt } from "../src/chat/chat-control.ts";
    import { buildCompactionExtension } from "../src/chat/compaction.ts";
    import { SessionStores } from "../src/chat/session-store.ts";
    import { removeStore } from "../src/chat/store-identity.ts";

    let server;
    const listen = Server.prototype.listen;
    Server.prototype.listen = function () {
      server = this;
      return listen.call(this, 0, "127.0.0.1");
    };

    let toolStarted;
    let releaseTool;
    const started = new Promise((resolve) => (toolStarted = resolve));
    const released = new Promise((resolve) => (releaseTool = resolve));
    const waitTool = defineTool({
      name: "wait_calibration",
      description: "Waits (test)",
      parameters: Type.Object({}),
      execute: async () => {
        toolStarted();
        await released;
        return { output: [{ type: "text", text: "finished" }] };
      },
    });
    const faux = fauxProvider({
      tokensPerSecond: 0,
      models: [{ id: "local-qwen", contextWindow: 64000, maxTokens: 4096 }],
    });
    const models = createModels();
    models.setProvider(faux.provider);
    const model = faux.getModel();
    const text = (message) => typeof message.content === "string" ? message.content : message.content.map((b) => b.text ?? "").join("");
    const FILLER = "T1 of qubit Q12 on chip 64Qv3. ".repeat(200);
    const seen = { summary: [], handoff: [] };
    let calls = 0;
    const reply = (ctx) => {
      const first = ctx.messages[0];
      const system = first?.role === "system" ? String(first.content) : "";
      const user = text(ctx.messages.filter((m) => m.role === "user").at(-1));
      if (system.startsWith("You are a context summarization assistant.")) {
        seen.summary.push(user);
        return fauxAssistantMessage(fauxText("## Goal\\n- Compare T1 on Q12"));
      }
      if (system.startsWith("You write handoff briefs.")) {
        seen.handoff.push(user);
        return fauxAssistantMessage(fauxText("Title: T1 follow-up\\n\\n## Goal\\n- Plot T1 of Q12"));
      }
      if (ctx.messages.at(-1).role === "user" && user.startsWith("WAIT")) {
        return fauxAssistantMessage([fauxToolCall("wait_calibration", {}, { id: "w" + ++calls })], { stopReason: "toolUse" });
      }
      return fauxAssistantMessage(fauxText("Answer: " + user.slice(0, 2) + " " + FILLER));
    };
    faux.setResponses(Array.from({ length: 100 }, () => reply));

    const dir = mkdtempSync(join(tmpdir(), "context-server-"));
    let openRegistries = 0;
    const stores = new SessionStores(
      models,
      () => {
        const registry = createRegistry();
        registry.install(defineExtension({ name: "t", tools: [waitTool] }));
        registry.install(buildCompactionExtension({ log: () => {} }));
        openRegistries++;
        return { registry, writeTools: {}, close: async () => { openRegistries--; } };
      },
      { stateDir: dir, workDir: dir, sandboxConfig: undefined, modelStreamTimeoutMs: 0 },
    );
    const seenAuth = [];
    // Pauses a context read or a store removal halfway, to interleave the other.
    const gates = {};
    const gate = (name) => {
      const g = {};
      g.entering = new Promise((resolve) => (g.entered = resolve));
      g.released = new Promise((resolve) => (g.release = resolve));
      gates[name] = g;
      return g;
    };
    mock.module("../src/runtime.ts", () => ({
      BACKGROUND_CONTEXT,
      SharedRuntime: { create: async () => ({
        listToolNames: () => [],
        expandSkillCommand: (message) => message,
        storePath: (owner, store) => stores.storePath(owner, store),
        steerReceipt: (owner, session, project, requestId, target = {}) =>
          readSteerReceipt(stores.storePath(owner, target.storeSessionId ?? session), project, requestId, BACKGROUND_CONTEXT, target.conversationId ?? ROOT_CONVERSATION_ID),
        openSession: (request, auth) => stores.openSession(request, auth),
        contextSnapshot: async (request) => {
          if (gates.read) {
            gates.read.entered();
            await gates.read.released;
          }
          return stores.contextSnapshot(request);
        },
        compactSession: (request, auth) => {
          seenAuth.push(auth.projectId);
          return stores.compactSession(request, auth);
        },
        handoffBrief: (request) => stores.handoffBrief(request),
        deleteSessionState: async (owner, store, generation) => {
          if (gates.delete) {
            gates.delete.entered();
            await gates.delete.released;
          }
          return removeStore(stores.storePath(owner, store), generation).outcome;
        },
      }) },
      answerText: async (conversation, id) => {
        const entry = await conversation.commit((tx) => tx.entry(AssistantEntry, id), BACKGROUND_CONTEXT);
        return entry.model[0].content.filter((b) => b.type === "text").map((b) => b.text).join("");
      },
      pendingApproval: async () => undefined,
    }));
    process.env.CHAT_PING_MS = "0";
    process.env.CHAT_TIMEOUT_MS = "0";
    process.env.CHAT_WRAP_UP_MS = "0";
    process.env.AGENT_RUNTIME_TOKEN = "test-runtime-token";
    process.env.QDASH_BASE_URL = "http://127.0.0.1:9";
    delete process.env.AGENT_RUNTIME_TOKEN_FILE;
    await import("../src/server.ts");
    if (!server.listening) await once(server, "listening");
    const base = "http://127.0.0.1:" + server.address().port;
    const headers = (token = "user-token") => ({
      "Content-Type": "application/json",
      Authorization: "Bearer test-runtime-token",
      ...(token ? { "x-qdash-token": token, "x-qdash-project-id": "p1" } : {}),
    });
    const post = (path, body, h = headers()) => fetch(base + path, { method: "POST", headers: h, body: JSON.stringify(body) });
    const lines = async (response) => (await response.text()).trim().split("\\n").filter(Boolean).map(JSON.parse);
    const chatModel = { provider: model.provider, name: model.id };
    const root = { owner_id: "alice", conversation_id: "c1", model: chatModel };
    const chat = async (body) => {
      const response = await post("/chat", body);
      assert.equal(response.status, 200, await response.clone().text());
      return (await lines(response)).find((line) => line.type === "done");
    };
    const entryCount = async () => {
      const storage = await openNodeSqliteStorage(stores.storePath("alice", "c1"));
      const harness = await Harness.open(storage, { models, registry: createRegistry(), readOnly: true }, BACKGROUND_CONTEXT);
      try {
        const conversation = await harness.conversation(ROOT_CONVERSATION_ID, BACKGROUND_CONTEXT);
        return (await conversation.entries({}, 1000, undefined, BACKGROUND_CONTEXT)).items.length;
      } finally {
        await harness.close(BACKGROUND_CONTEXT);
      }
    };

    try {
      // A chat without a store has an empty context, and reading it creates no store.
      let response = await post("/chat/context", root);
      assert.equal(response.status, 200);
      assert.deepEqual(await response.json(), {
        estimated_tokens: 0,
        context_window: 64000,
        utilization: 0,
        active_message_count: 0,
        compaction_count: 0,
        latest_compaction: null,
        model: { provider: model.provider, name: model.id },
      });
      assert.equal(existsSync(stores.storePath("alice", "c1")), false);
      // Compacting it compacts nothing; handing it off has nothing to hand off.
      response = await post("/chat/compact", root);
      assert.equal(response.status, 200);
      assert.equal((await response.json()).compacted, false);
      response = await post("/chat/handoff", root);
      assert.equal(response.status, 409);
      assert.equal((await response.json()).reason, "empty_conversation");

      // Malformed and unauthenticated requests are refused.
      response = await post("/chat/context", { owner_id: "alice" });
      assert.equal(response.status, 400);
      response = await post("/chat/context", root, headers(null));
      assert.equal(response.status, 401);
      response = await post("/chat/context", { ...root, store_conversation_id: "x" });
      assert.equal(response.status, 400);
      response = await post("/chat/compact", { ...root, instructions: "x".repeat(2001) });
      assert.equal(response.status, 400);
      response = await post("/chat/handoff", { ...root, goal: 7 });
      assert.equal(response.status, 400);

      for (const [i, q] of ["Q1", "Q2", "Q3"].entries()) {
        assert.match((await chat({ ...root, request_id: "t" + i, message: q })).text, /^Answer: Q/);
      }
      response = await post("/chat/context", root);
      const filled = await response.json();
      assert.equal(filled.active_message_count, 6);
      assert.ok(filled.estimated_tokens > 0);
      assert.equal(filled.compaction_count, 0);

      // While a turn runs, the context is still read, but no compaction starts.
      const running = post("/chat", { ...root, request_id: "t-wait", message: "WAIT here" });
      await started;
      response = await post("/chat/context", root);
      assert.equal(response.status, 200);
      assert.ok((await response.json()).active_message_count >= 7);
      response = await post("/chat/compact", root);
      assert.equal(response.status, 409);
      assert.equal((await response.json()).reason, "busy");
      releaseTool();
      const waited = await running;
      assert.equal(waited.status, 200);
      await lines(waited);

      // Idle: the compaction runs with the user's focus and is reported with the new context.
      const idle = await (await post("/chat/context", root)).json();
      response = await post("/chat/compact", { ...root, instructions: "  keep chip IDs  " });
      assert.equal(response.status, 200);
      const compacted = await response.json();
      assert.equal(compacted.compacted, true);
      assert.equal(compacted.summary, "## Goal\\n- Compare T1 on Q12");
      assert.equal(compacted.context.compaction_count, 1);
      assert.equal(compacted.context.latest_compaction.summary, compacted.summary);
      assert.ok(compacted.context.active_message_count < idle.active_message_count);
      assert.match(seen.summary.at(-1), /Additional focus: keep chip IDs/);
      response = await post("/chat/context", root);
      assert.deepEqual(await response.json(), compacted.context);
      assert.ok(compacted.context.estimated_tokens < idle.estimated_tokens);

      // A handoff writes nothing to the chat.
      const before = await entryCount();
      response = await post("/chat/handoff", { ...root, goal: "plot the trend" });
      assert.equal(response.status, 200);
      assert.deepEqual(await response.json(), { title: "T1 follow-up", prompt: "## Goal\\n- Plot T1 of Q12" });
      assert.match(seen.handoff.at(-1), /The new chat should focus on: plot the trend/);
      assert.equal(await entryCount(), before);

      // A request about an earlier incarnation of the store is refused.
      response = await post("/chat/context", { ...root, store_generation: "g-old" });
      assert.equal(response.status, 200, "a legacy store is readable by any generation");
      response = await post("/chat/compact", { ...root, store_generation: "g1" });
      assert.equal(response.status, 200);
      response = await post("/chat/context", { ...root, store_generation: "g-old" });
      assert.equal(response.status, 409);
      assert.equal((await response.json()).reason, "stale_store");

      // A removal waits for a read in progress, so the read never reopens a removed store.
      const path = stores.storePath("alice", "c1");
      const del = (generation) => fetch(base + "/session", {
        method: "DELETE",
        headers: headers(),
        body: JSON.stringify({ owner_id: "alice", conversation_id: "c1", store_generation: generation }),
      });
      let paused = gate("read");
      const reading = post("/chat/context", { ...root, store_generation: "g1" });
      await paused.entering;
      response = await del("g1");
      assert.equal(response.status, 409);
      assert.equal((await response.json()).reason, "store_busy");
      paused.release();
      delete gates.read;
      assert.equal((await reading).status, 200);
      assert.ok(existsSync(path));

      // A read that arrives while the store is being removed is refused without opening it.
      paused = gate("delete");
      const deleting = del("g1");
      await paused.entering;
      response = await post("/chat/context", { ...root, store_generation: "g1" });
      assert.equal(response.status, 409);
      response = await post("/chat/handoff", { ...root, store_generation: "g1" });
      assert.equal(response.status, 409);
      paused.release();
      delete gates.delete;
      response = await deleting;
      assert.equal(response.status, 200, await response.clone().text());
      assert.equal(existsSync(path), false);

      // After the removal, reads report an empty or a stale chat and never recreate the file.
      response = await post("/chat/context", root);
      assert.equal(response.status, 200);
      assert.equal((await response.json()).active_message_count, 0);
      response = await post("/chat/context", { ...root, store_generation: "g1" });
      assert.ok([200, 409].includes(response.status), String(response.status));
      response = await post("/chat/handoff", { ...root, store_generation: "g1" });
      assert.equal(response.status, 409);
      assert.equal(existsSync(path), false);

      assert.ok(seenAuth.every((project) => project === "p1"), JSON.stringify(seenAuth));
      assert.equal(openRegistries, 0, "every store opened with tools was closed");
    } finally {
      server.closeAllConnections();
      await new Promise((resolve) => server.close(resolve));
      rmSync(dir, { recursive: true, force: true });
    }
    console.log("CONTEXT_OK");
  `;
    const result = spawnSync("bun", ["--eval", script], {
      cwd: new URL(".", import.meta.url),
      encoding: "utf8",
      timeout: 80_000,
    });
    assert.equal(result.status, 0, `${result.error ?? ""}\n${result.stdout}\n${result.stderr}`);
    assert.match(result.stdout, /CONTEXT_OK/);
  },
);
