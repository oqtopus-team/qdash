/**
 * The durable stores of chats: where each lives, and opening, forking, and removing them.
 * `SharedRuntime` (runtime.ts) owns one `SessionStores` and delegates its store methods here.
 */
import { existsSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";
import type { ModelRuntime } from "@earendil-works/pi-coding-agent";
import {
  createRegistry,
  Harness,
  ROOT_CONVERSATION_ID,
  type ConversationId,
  type Harness as DurableHarness,
  type HarnessSettings,
  type ModelRef,
} from "@earendil-works/pi-durable";
import { openNodeSqliteStorage } from "@earendil-works/pi-durable/storage/sqlite/node";
import { imageLimits, type ImageProcessor } from "@earendil-works/pi-durable/tools";

import {
  missingCredentialMessage,
  NATIVE_API_KEY_ENV,
  PROVIDER_ALIASES,
  supportedThinkingLevel,
} from "../config/models-config.ts";
import type { PageContext } from "../context/page-context.ts";
import { logDurableReport } from "../durable/durable-report.ts";
import type { QDashWriteTools } from "../durable/durable-tools.ts";
import { createQDashConnection, type QDashAuth, type QDashConnection } from "../server/auth.ts";
import { SandboxWorkspace, removeWorkspace, type SandboxConfig } from "../workspace/sandbox-env.ts";
import { BranchError, branchFrom, openBranch } from "./branch.ts";
import { compactionBudget, type CompactionBudget } from "./budget.ts";
import { CHAT_QUEUE_SETTINGS, readSteerReceipt, type SteerOutcome } from "./chat-control.ts";
import type { ChatRegistry } from "./chat-registry.ts";
import {
  fitInputContent,
  sessionStorageName,
  type BranchRequest,
  type OpenDurableSession,
  type SessionRequest,
  type StoreTarget,
} from "./session-api.ts";
import { removeStore, workspaceMarker } from "./store-identity.ts";

/** Builds the tool registry of one chat for its QDash connection and the user's settings. */
export type BuildChatRegistry = (
  connection: QDashConnection,
  userInstructions?: string,
  pageContext?: PageContext,
  options?: { readOnly?: boolean },
) => ChatRegistry;

/** Process-wide paths and limits the stores use, read once from the environment (see runtime.ts). */
export interface SessionStoreConfig {
  /** Where the SQLite stores live. */
  stateDir: string;
  /** The working directory of a chat without an Agent workspace. */
  workDir: string;
  /** The Agent workspace (agent-sandbox); unset, chats have no shell or files. */
  sandboxConfig: SandboxConfig | undefined;
  /** One model request's timeout. */
  modelStreamTimeoutMs: number;
}

/** The chat stores of one runtime: every store is one SQLite file per owner and store session. */
export class SessionStores {
  constructor(
    private readonly modelRuntime: ModelRuntime,
    private readonly buildChatRegistry: BuildChatRegistry,
    private readonly config: SessionStoreConfig,
    private readonly modelCompactionOverrides: Readonly<Record<string, CompactionBudget>> = {},
    /** Shared pi-images processor for user-attached images. */
    private readonly imageProcessor?: ImageProcessor,
  ) {}

  /** Resolve a configured QDash model without allowing an invisible fallback. */
  private resolveModelWithLimits(
    provider: string | undefined,
    modelName: string | undefined,
  ): { ref: ModelRef; contextWindow: number; maxTokens: number } {
    if (!provider || !modelName) throw new Error("provider and model name are required");
    const providerId = PROVIDER_ALIASES[provider] ?? provider;
    const model = this.modelRuntime.getModel(providerId, modelName);
    if (!model) {
      throw new Error(
        `unknown model ${providerId}/${modelName}: not declared in chat.yaml or evaluation.yaml`,
      );
    }
    return {
      ref: { provider: providerId, modelId: modelName },
      contextWindow: model.contextWindow,
      maxTokens: model.maxTokens,
    };
  }

  /**
   * Where one steer stands, read from the session's store without opening a
   * harness: no recovery, task, or admission. SQLite may still take the store's
   * lock briefly (see `readSteerReceipt`).
   */
  async steerReceipt(
    ownerId: string,
    sessionId: string,
    projectId: string | undefined,
    requestId: string,
    target: StoreTarget = {},
  ): Promise<SteerOutcome | "wrong_project"> {
    const path = join(
      this.config.stateDir,
      sessionStorageName(ownerId, target.storeSessionId ?? sessionId),
    );
    return readSteerReceipt(
      path,
      projectId,
      requestId,
      BACKGROUND_CONTEXT,
      target.conversationId ?? ROOT_CONVERSATION_ID,
    );
  }

  /** Where the SQLite store of one owner and store session lives. */
  storePath(ownerId: string, storeSessionId: string): string {
    return join(this.config.stateDir, sessionStorageName(ownerId, storeSessionId));
  }

  /**
   * Delete a closed durable store and its workspace, if the store is
   * `generation` (see store-identity.ts). A store holds a chat and every branch
   * of it, so QDash deletes it only with the last chat session that uses it; Pi
   * has no way to delete one conversation of a store. The caller holds the store.
   */
  async deleteSessionState(
    ownerId: string,
    sessionId: string,
    generation?: string,
  ): Promise<"removed" | "absent" | "stale"> {
    // Only a session that used its workspace has a directory to remove; for the
    // others (most evaluations, chats that never ran code) no daemon is started.
    const { outcome, hadWorkspace } = removeStore(this.storePath(ownerId, sessionId), generation);
    if (outcome === "stale" || !this.config.sandboxConfig || !hadWorkspace) return outcome;
    try {
      await removeWorkspace(this.config.sandboxConfig, ownerId, sessionId);
    } catch (error) {
      // The store is gone either way; a workspace left behind is only disk.
      console.warn(`[agent-runtime] could not remove the workspace of ${sessionId}:`, error);
    }
    return outcome;
  }

  /**
   * Open a store only to cancel work in it (see `stopStoredConversation`):
   * no extension, so no tool, hook, or extension task of the chat is
   * registered, no workspace, and no QDash connection. Scheduling starts
   * paused. The caller holds the store and has checked that it exists.
   */
  async openStoreForCleanup(
    ownerId: string,
    storeSessionId: string,
  ): Promise<{ harness: DurableHarness; close(): Promise<void> }> {
    const storageName = sessionStorageName(ownerId, storeSessionId);
    const harness = await Harness.open(
      await openNodeSqliteStorage(join(this.config.stateDir, storageName)),
      {
        // Only for a deferred response a stopped run still polls: its abort cancels it.
        models: this.modelRuntime,
        registry: createRegistry(),
        onReport: (report) => logDurableReport(storageName, report),
        settings: { ...CHAT_QUEUE_SETTINGS },
      },
      BACKGROUND_CONTEXT,
    );
    return { harness, close: () => harness.close(BACKGROUND_CONTEXT) };
  }

  /**
   * Open a chat's store with its tools, as `openSession` and `forkSession` do.
   * Scheduling starts paused. The workspace and its marker belong to the store,
   * so every conversation of it shares the same directory.
   */
  private async openStore(
    ownerId: string,
    storeSessionId: string,
    auth: QDashAuth,
    options: {
      userInstructions?: string;
      pageContext?: PageContext;
      readOnly?: boolean;
      settings?: Pick<HarnessSettings, "compaction">;
    } = {},
  ): Promise<{
    harness: DurableHarness;
    writeTools: QDashWriteTools;
    workspace: SandboxWorkspace | undefined;
    close(): Promise<void>;
  }> {
    const storageName = sessionStorageName(ownerId, storeSessionId);
    const path = join(this.config.stateDir, storageName);
    const connection = await createQDashConnection(auth);
    const workspace = this.config.sandboxConfig
      ? new SandboxWorkspace(this.config.sandboxConfig, ownerId, storeSessionId)
      : undefined;
    // Remembered next to the store once the directory exists, so deleting the
    // session later knows whether there is a workspace to remove.
    const marker = workspaceMarker(path);
    let marked = existsSync(marker);
    const workspaceEnv = async (target: { cwd?: string }) => {
      const env = await workspace!.env(target.cwd);
      if (!marked) {
        writeFileSync(marker, "");
        marked = true;
      }
      return env;
    };
    let harness: DurableHarness | undefined;
    let closeTools: (() => Promise<void>) | undefined;
    const close = async () => {
      try {
        await harness?.close(BACKGROUND_CONTEXT);
      } finally {
        // After the harness: no script starts once its sandbox is closed, and
        // a script still running resumes with the session's next sandbox.
        try {
          await closeTools?.();
        } finally {
          workspace?.close();
          await connection.close();
        }
      }
    };
    try {
      const {
        registry,
        writeTools,
        close: closeRegistry,
      } = this.buildChatRegistry(connection, options.userInstructions, options.pageContext, {
        readOnly: options.readOnly === true,
      });
      closeTools = closeRegistry;
      harness = await Harness.open(
        await openNodeSqliteStorage(path),
        {
          models: this.modelRuntime,
          registry,
          ...(workspace ? { env: workspaceEnv } : {}),
          onReport: (report) => logDurableReport(storageName, report),
          settings: {
            stream: { timeoutMs: this.config.modelStreamTimeoutMs },
            ...CHAT_QUEUE_SETTINGS,
            ...options.settings,
          },
        },
        BACKGROUND_CONTEXT,
      );
      return { harness, writeTools, workspace, close };
    } catch (error) {
      await close();
      throw error;
    }
  }

  /**
   * Open or recover the SQLite-backed conversation of one user/session: the
   * root of its own store, or the branch `request.conversationId` of the store
   * `request.storeSessionId`. Task scheduling starts paused;
   * `harness.resume()` or a submit starts it.
   */
  async openSession(request: SessionRequest, auth: QDashAuth): Promise<OpenDurableSession> {
    const {
      ref: model,
      contextWindow,
      maxTokens,
    } = this.resolveModelWithLimits(request.provider, request.modelName);
    // A native catalog model without its key is refused here, named, never swapped for another.
    const missing =
      model.provider in NATIVE_API_KEY_ENV
        ? missingCredentialMessage(
            model.provider,
            model.modelId,
            (await this.modelRuntime.checkAuth(model.provider)) !== undefined,
          )
        : undefined;
    if (missing) throw new Error(missing);
    const selectedBudget = compactionBudget(contextWindow, maxTokens);
    const opened = await this.openStore(
      request.ownerId,
      request.storeSessionId ?? request.sessionId,
      auth,
      {
        userInstructions: request.userInstructions,
        pageContext: request.pageContext,
        readOnly: request.readOnly === true,
        settings: {
          compaction: {
            enabled: true,
            ...selectedBudget,
            modelOverrides: {
              ...this.modelCompactionOverrides,
              [`${model.provider}/${model.modelId}`]: selectedBudget,
            },
          },
        },
      },
    );
    const { harness, writeTools, workspace, close } = opened;
    try {
      // A level the model cannot run (Off on a model whose thinking is always on) runs at the
      // nearest one it can, not at pi's fallback effort (see supportedThinkingLevel).
      const catalogModel = this.modelRuntime.getModel(model.provider, model.modelId);
      const thinkingLevel = supportedThinkingLevel(catalogModel, request.thinkingLevel);
      const limits = imageLimits(catalogModel);
      const agent = {
        model,
        ...(thinkingLevel ? { thinkingLevel } : {}),
        // Where the harness builds the workspace environment: a directory of
        // the agent-sandbox container, not of this one.
        cwd: workspace?.cwd ?? this.config.workDir,
      };
      // A branch keeps the agent it was forked with; this turn's model and
      // thinking level apply from here, as for the root.
      const conversation =
        request.conversationId === undefined
          ? await harness.root(BACKGROUND_CONTEXT, { agent })
          : await openBranch(harness, request.conversationId, BACKGROUND_CONTEXT);
      await conversation.configure(agent, BACKGROUND_CONTEXT);
      // Scheduling is not resumed here: the first call that asks for progress
      // (a submit) resumes it, or the caller does once it watches the
      // conversation, so a run recovered from a crash is seen from its start.
      const processor = this.imageProcessor;
      return {
        harness,
        conversation,
        writeTools,
        ...(processor
          ? { fitInputContent: (content) => fitInputContent(content, limits, processor) }
          : {}),
        close,
      };
    } catch (error) {
      await close();
      throw error;
    }
  }

  /**
   * Fork a branch of a chat at one of its answers, in the chat's store (see
   * branch.ts). Opens the store with the caller's credentials and never resumes
   * scheduling, so nothing runs while it checks and forks; the caller holds
   * the store exclusively. Writes nothing to the source conversation.
   */
  async forkSession(
    request: BranchRequest,
    auth: QDashAuth,
  ): Promise<{ conversationId: ConversationId; created: boolean }> {
    const path = join(
      this.config.stateDir,
      sessionStorageName(request.ownerId, request.storeSessionId),
    );
    // Opening a missing store would create an empty one.
    if (!existsSync(path))
      throw new BranchError("store_not_found", "the chat's store was not found");
    const { harness, close } = await this.openStore(request.ownerId, request.storeSessionId, auth);
    try {
      const source =
        request.sourceConversationId === undefined
          ? await harness.conversation(ROOT_CONVERSATION_ID, BACKGROUND_CONTEXT)
          : await openBranch(harness, request.sourceConversationId, BACKGROUND_CONTEXT);
      if (!source)
        throw new BranchError("conversation_not_found", "the chat's conversation was not found");
      return await branchFrom(
        harness,
        source,
        request.at,
        request.targetSessionId,
        BACKGROUND_CONTEXT,
      );
    } finally {
      await close();
    }
  }
}
