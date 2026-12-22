// Preloaded into `bun src/server.ts` by mcp-drain.test.mjs: the server runs as the main
// module, so it owns SIGTERM as in production, with a stub runtime and a random port it
// reports on stdout.
import { Server } from "node:http";

import { mock } from "bun:test";
import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";

const listen = Server.prototype.listen;
Server.prototype.listen = function () {
  this.once("listening", () => console.log(`TEST_PORT ${this.address().port}`));
  return listen.call(this, 0, "127.0.0.1");
};

mock.module("../../src/runtime.ts", () => ({
  BACKGROUND_CONTEXT,
  SharedRuntime: {
    create: async () => ({
      listToolNames: () => [],
      expandSkillCommand: (message) => message,
      storePath: () => "/nonexistent/mcp-drain/store.sqlite",
      chatSkills: () => [],
      chatModels: async () => [],
      evaluationModels: async () => [],
      chatSystemPrompt: () => ({}),
      // Resolves after a delay, so the test sees the server await cleanup before exiting.
      dispose: async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
        console.log("TEST_DISPOSED");
      },
    }),
  },
  answerText: async () => "",
  pendingApproval: async () => undefined,
}));
