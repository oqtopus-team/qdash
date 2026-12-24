import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";

import { BACKGROUND_CONTEXT as context } from "@earendil-works/chord/context";
import { fauxProvider } from "@earendil-works/pi-ai";
import { createModels } from "@earendil-works/pi-ai/models";
import { createRegistry, Harness, ROOT_CONVERSATION_ID } from "@earendil-works/pi-durable";
import { openNodeSqliteStorage } from "@earendil-works/pi-durable/storage/sqlite/node";

import { openStoreForReading } from "../src/chat/store-reader.ts";

function models() {
  const faux = fauxProvider({ models: [{ id: "local-qwen", contextWindow: 64_000 }] });
  const registry = createModels();
  registry.setProvider(faux.provider);
  return { models: registry, ref: { provider: faux.provider.id, modelId: "local-qwen" } };
}

/** A store at `path` with a root conversation, written and closed by its writer. */
async function writeStore(path) {
  const { models: m, ref } = models();
  const harness = await Harness.open(
    await openNodeSqliteStorage(path),
    { models: m, registry: createRegistry() },
    context,
  );
  await harness.root(context, { agent: { model: ref } });
  await harness.close(context);
}

async function withDir(body) {
  const dir = mkdtempSync(join(tmpdir(), "store-reader-"));
  try {
    await body(dir);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test("a store is read on a read-only connection while a writer holds its write lock", async () => {
  await withDir(async (dir) => {
    const path = join(dir, "chat.db");
    await writeStore(path);
    // A turn's write transaction, open for the whole read. node:sqlite waits for a
    // lock synchronously, so a reader that needed it would fail with "database is
    // locked" after its 50 ms busy timeout instead of reading.
    const writer = new DatabaseSync(path, { timeout: 0 });
    writer.exec("BEGIN IMMEDIATE");
    try {
      const { storage, readOnly } = await openStoreForReading(path, 50);
      assert.equal(readOnly, true);
      const harness = await Harness.open(
        storage,
        { models: models().models, registry: createRegistry(), readOnly: true },
        context,
      );
      try {
        const root = await harness.conversation(ROOT_CONVERSATION_ID, context);
        assert.ok(root);
        assert.deepEqual((await root.context(context)).messages, []);
      } finally {
        await harness.close(context);
      }
    } finally {
      writer.exec("ROLLBACK");
      writer.close();
    }
  });
});

test("an open reader does not keep a writer from taking the write lock", async () => {
  await withDir(async (dir) => {
    const path = join(dir, "chat.db");
    await writeStore(path);
    const { storage } = await openStoreForReading(path, 50);
    const writer = new DatabaseSync(path, { timeout: 0 });
    try {
      writer.exec("BEGIN IMMEDIATE");
      writer.exec("COMMIT");
    } finally {
      writer.close();
      await storage.close(context);
    }
  });
});

test("a store that still needs a migration opens on a writable connection", async () => {
  await withDir(async (dir) => {
    const path = join(dir, "chat.db");
    writeFileSync(path, "");
    const { storage, readOnly } = await openStoreForReading(path, 50);
    assert.equal(readOnly, false);
    await storage.close(context);
  });
});
