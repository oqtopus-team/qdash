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
  type Conversation,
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
  compactConversation,
  ContextOpError,
  emptySnapshot,
  manualCompactionBudget,
  readContextSnapshot,
  writeHandoff,
  type ContextSnapshot,
  type HandoffBrief,
  type ModelLookup,
} from "./context-ops.ts";
import {
  fitInputContent,
  sessionStorageName,
  type BranchRequest,
  type ContextRequest,
  type OpenDurableSession,
  type SessionRequest,
  type StoreTarget,
} from "./session-api.ts";
import { removeStore, workspaceMarker } from "./store-identity.ts";
import { openStoreForReading } from "./store-reader.ts";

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

  /** Model limits from the runtime's catalog, for a context snapshot. */
  private readonly lookupModel: ModelLookup = (ref) =>
    this.modelRuntime.getModel(ref.provider, ref.modelId);

  /** The chat's default model as a reference, or undefined when the catalog lacks it. */
  private fallbackModel(request: ContextRequest): ModelRef | undefined {
    if (!request.provider || !request.modelName) return undefined;
    const provider = PROVIDER_ALIASES[request.provider] ?? request.provider;
    return this.modelRuntime.getModel(provider, request.modelName)
      ? { provider, modelId: request.modelName }
      : undefined;
  }

  /**
   * Open a store for reading only, as a viewer: no extension, workspace, or
   * QDash connection, and no recovery, on a read-only SQLite connection that
   * takes no write lock (see store-reader.ts), so it is read beside a turn of
   * the store without either waiting. `undefined` when the store does not exist yet.
   */
  private async openForReading(
    request: ContextRequest,
  ): Promise<{ harness: DurableHarness; close(): Promise<void> } | undefined> {
    const storeSessionId = request.storeSessionId ?? request.sessionId;
    const storageName = sessionStorageName(request.ownerId, storeSessionId);
    const path = join(this.config.stateDir, storageName);
    // Opening a missing store would create an empty one. The caller keeps the store
    // from being removed while it reads (see `ServerContext.readers`), so it cannot be
    // removed between this check and the open.
    if (!existsSync(path)) return undefined;
    const { storage } = await openStoreForReading(path, READ_BUSY_TIMEOUT_MS);
    const harness = await Harness.open(
      storage,
      {
        models: this.modelRuntime,
        registry: createRegistry(),
        readOnly: true,
        onReport: (report) => logDurableReport(storageName, report),
      },
      BACKGROUND_CONTEXT,
    );
    return { harness, close: () => harness.close(BACKGROUND_CONTEXT) };
  }

  /** The request's conversation in an open store, or undefined for a root not created yet. */
  private async conversationOf(
    harness: DurableHarness,
    request: ContextRequest,
  ): Promise<Conversation | undefined> {
    if (request.conversationId === undefined) {
      return harness.conversation(ROOT_CONVERSATION_ID, BACKGROUND_CONTEXT);
    }
    try {
      return await openBranch(harness, request.conversationId, BACKGROUND_CONTEXT);
    } catch (error) {
      if (error instanceof BranchError) {
        throw new ContextOpError("conversation_not_found", "the chat's conversation was not found");
      }
      throw error;
    }
  }

  /**
   * How full a chat's model context is, read from its store without a writer
   * (see `openForReading`). A chat without a store yet has an empty context.
   */
  async contextSnapshot(request: ContextRequest): Promise<ContextSnapshot> {
    const fallback = this.fallbackModel(request);
    const opened = await this.openForReading(request);
    if (!opened) return emptySnapshot(fallback, this.lookupModel);
    try {
      const conversation = await this.conversationOf(opened.harness, request);
      if (!conversation) return emptySnapshot(fallback, this.lookupModel);
      return await readContextSnapshot(
        conversation,
        this.lookupModel,
        fallback,
        BACKGROUND_CONTEXT,
      );
    } finally {
      await opened.close();
    }
  }

  /**
   * Compact an idle chat's context now, with the chat's tools and QDash's
   * compaction hook installed (see context-ops.ts). The conversation's own
   * model decides the thresholds; the manual compaction keeps less recent
   * context than a turn's would. The caller holds the store exclusively.
   */
  async compactSession(
    request: ContextRequest & { instructions?: string },
    auth: QDashAuth,
  ): Promise<{ compacted: boolean; summary: string | null; context: ContextSnapshot }> {
    const fallback = this.fallbackModel(request);
    // Read first, without a writer: the conversation's model sets the thresholds the writer opens with.
    const reading = await this.openForReading(request);
    if (!reading) {
      return {
        compacted: false,
        summary: null,
        context: emptySnapshot(fallback, this.lookupModel),
      };
    }
    let snapshot: ContextSnapshot;
    try {
      const conversation = await this.conversationOf(reading.harness, request);
      if (!conversation) {
        return {
          compacted: false,
          summary: null,
          context: emptySnapshot(fallback, this.lookupModel),
        };
      }
      snapshot = await readContextSnapshot(
        conversation,
        this.lookupModel,
        fallback,
        BACKGROUND_CONTEXT,
      );
    } finally {
      await reading.close();
    }
    const ref = snapshot.model;
    const model = ref ? this.modelRuntime.getModel(ref.provider, ref.name) : undefined;
    if (!ref || !model) throw new ContextOpError("no_model", "the chat's model is not available");
    const budget = manualCompactionBudget(compactionBudget(model.contextWindow, model.maxTokens));
    const { harness, close } = await this.openStore(
      request.ownerId,
      request.storeSessionId ?? request.sessionId,
      auth,
      {
        settings: {
          compaction: {
            enabled: true,
            ...budget,
            modelOverrides: { [`${ref.provider}/${ref.name}`]: budget },
          },
        },
      },
    );
    try {
      const conversation = await this.conversationOf(harness, request);
      if (!conversation) {
        throw new ContextOpError("conversation_not_found", "the chat's conversation was not found");
      }
      const result = await compactConversation(
        harness,
        conversation,
        request.instructions,
        BACKGROUND_CONTEXT,
      );
      const context = await readContextSnapshot(
        conversation,
        this.lookupModel,
        fallback,
        BACKGROUND_CONTEXT,
      );
      return { ...result, context };
    } finally {
      await close();
    }
  }

  /**
   * A brief that continues a chat in a new one, written by the chat's model
   * from its store opened for reading only: the chat is neither changed nor
   * compacted.
   */
  async handoffBrief(request: ContextRequest & { goal?: string }): Promise<HandoffBrief> {
    const opened = await this.openForReading(request);
    if (!opened) {
      throw new ContextOpError("empty_conversation", "the chat has nothing to hand off yet");
    }
    try {
      const conversation = await this.conversationOf(opened.harness, request);
      if (!conversation) {
        throw new ContextOpError("empty_conversation", "the chat has nothing to hand off yet");
      }
      return await writeHandoff(
        conversation,
        this.modelRuntime,
        this.fallbackModel(request),
        request.goal,
        BACKGROUND_CONTEXT,
        { timeoutMs: this.config.modelStreamTimeoutMs },
      );
    } finally {
      await opened.close();
    }
  }
}

/**
 * How long a read of a store waits for a SQLite lock before it fails: only WAL
 * recovery, or the open of a store that still needs a migration, waits on a writer.
 */
const READ_BUSY_TIMEOUT_MS = 5_000;
