import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";
import { ModelRuntime } from "@earendil-works/pi-coding-agent";
import type { ConversationId, Harness as DurableHarness } from "@earendil-works/pi-durable";
import { createNodePiImages } from "@earendil-works/pi-durable/images/pi-images/node";
import type { ImageProcessor } from "@earendil-works/pi-durable/tools";

import type { QDashAuth, QDashConnection } from "./server/auth.ts";
import {
  ALLOWED_TOOL_NAMES,
  ALLOWLISTED_PACKAGES,
  isDeferredTool,
  REVIEWED_WRITE_TOOL_NAMES,
  SESSION_GRANTED_WRITE_TOOL_NAMES,
} from "./tools/allowed-tools.ts";
import type { CompactionBudget } from "./chat/budget.ts";
import { chartTool } from "./tools/chart-tool.ts";
import { buildCompactionExtension } from "./chat/compaction.ts";
import {
  buildChatRegistry as buildChatRegistryFor,
  buildAgentExtension,
  type ChatRegistryParts,
} from "./chat/chat-registry.ts";
import type { SteerOutcome } from "./chat/chat-control.ts";
import {
  chatSystemPromptOf,
  type BranchRequest,
  type ChatSystemPrompt,
  type ContextRequest,
  type OpenDurableSession,
  type SessionRequest,
  type StoreTarget,
} from "./chat/session-api.ts";
import type { ContextSnapshot, HandoffBrief } from "./chat/context-ops.ts";
import { SessionStores, type BuildChatRegistry } from "./chat/session-store.ts";
import {
  CODEMODE_GUIDELINE,
  CODEMODE_TOOL_NAME,
  deferredToolsGuideline,
  TOOL_SEARCH_TOOL_NAME,
} from "./tools/codemode.ts";
import { uiTool } from "./tools/ui-tool.ts";
import {
  buildPresentationTools,
  PRESENTATION_GUIDELINE,
  PRESENTATION_INTERNAL_CALLS,
  PRESENT_TOOL,
  configurePresentation,
} from "./tools/presentation-tool.ts";
import { configureClassifierModels, readClassifierConfig } from "./config/classifier-models.ts";
import {
  buildClassifyChatTool,
  CLASSIFY_CHAT_TOOL,
  CLASSIFY_GUIDELINE,
  configureClassify,
} from "./tools/classify-tool.ts";
import { loadLanguageConfig } from "./config/config.ts";
import { CONTAINER_CONFIG_ROOT, resolveConfigOverrideDir } from "./config/config-layers.ts";
import { agentConfigRoot } from "./config/embedded-config.ts";
import { sandboxConfigFromEnv, WORKSPACE_TOOL_NAMES } from "./workspace/sandbox-env.ts";
import { askUserTool } from "./tools/ask-tool.ts";
import {
  buildLocalToolGuide,
  bundledExtensions,
  createBundledResourceLoader,
  describeBundledExtensions,
  embeddedSkills,
  isTrustedExtension,
  localToolNames,
  trustedBundleRoots,
} from "./config/bundled-extensions.ts";
import { runtimeAssets } from "./config/runtime-assets.ts";
import type { EvaluateResult, PromptPreview, PromptPreviewRequest } from "./context/evaluate.ts";
import {
  EvaluationRunner,
  type DirectEvaluateRequest,
  type EnabledTool,
  type PlannerEvaluateRequest,
} from "./context/evaluation-runner.ts";
import { createBoundedImageProcessor } from "./context/image-fit.ts";
import { resolveAgentConfigPaths, resolveAgentModelFiles } from "./config/agent-profile.ts";
import {
  chatCompactionOverrides,
  chatModelAvailability,
  evaluationModelAvailability,
  writeModelsConfig,
  type ChatModelAvailability,
} from "./config/models-config.ts";
import type { PageContext } from "./context/page-context.ts";
import { buildSystemPrompt } from "./context/prompt.ts";
import {
  buildSkillTool,
  expandSkillCommand,
  readSkill,
  skillCommands,
  type SkillCommand,
  type SkillSummary,
} from "./tools/skill-tool.ts";
import {
  buildIntentGuide,
  extractToolGuide,
  TOOL_GUIDE_SKILL,
  toolGuideNames,
} from "./tools/tool-guide.ts";

export {
  answerText,
  chatSystemPromptOf,
  fitInputContent,
  pendingApproval,
  sessionStorageName,
  type BranchRequest,
  type ChatSystemPrompt,
  type ContextRequest,
  type OpenDurableSession,
  type SessionRequest,
  type StoreTarget,
  type ThinkingLevel,
} from "./chat/session-api.ts";

const AGENT_DIR = process.env.PI_CODING_AGENT_DIR?.trim() || "/app/.pi-agent";
const WORK_DIR = process.env.AGENT_WORK_DIR?.trim() || "/app/workspace";
const STATE_DIR = process.env.AGENT_STATE_DIR?.trim() || "/app/state";
// config.yaml (AGENT_CONFIG_PATH) and the optional classifier.yaml
// (CLASSIFIER_CONFIG_PATH) default to agent/ of QDASH_CONFIG_DIR, in the container
// /app/config; chat.yaml and
// evaluation.yaml, or those of QDASH_AGENT_PROFILE, sit next to config.yaml.
// All are resolved once per process in SharedRuntime.create (see
// agent-profile.ts). The classifier models back present_results and classify
// when one of them is usable. Files under QDASH_CONFIG_OVERRIDE_DIR, by default
// /app/config.d when it exists, are deep-merged over the bundled ones
// (see config-layers.ts).
const CONFIG_ROOT = process.env.QDASH_CONFIG_DIR?.trim() || CONTAINER_CONFIG_ROOT;
// One model request; a whole turn is bounded by the server's own timers.
const MODEL_STREAM_TIMEOUT_MS = Number(process.env.MODEL_STREAM_TIMEOUT_MS ?? 180_000);
// The Agent workspace (agent-sandbox container); without it the chat has no
// shell or files, only QDash tools.
const SANDBOX_CONFIG = sandboxConfigFromEnv();
// The pi packages built into this image or executable are the only extensions and skills
// loaded (see bundled-extensions.ts). Those outside the allowlisted packages
// are trusted as a whole.
const BUNDLED =
  runtimeAssets().bundled ??
  bundledExtensions(fileURLToPath(new URL("../../packages/", import.meta.url)));
const EXTENSION_PATHS = trustedBundleRoots(BUNDLED, ALLOWLISTED_PACKAGES);

/** Report a `models.json` load or validation error on `modelRuntime`, matching Pi's startup warning. */
export function warnModelsJsonError(
  modelRuntime: Pick<ModelRuntime, "getError">,
  warn: (message: string) => void = console.warn,
): string | undefined {
  const error = modelRuntime.getError();
  if (error) warn(`[agent-runtime] models.json error: ${error}`);
  return error;
}

/** Process-wide model, extension, and durable-harness configuration. */
export class SharedRuntime {
  /** The chats' durable stores: where they live, and opening, forking, and removing them. */
  private readonly stores: SessionStores;
  /** Evaluations of a task result outside a chat. */
  private readonly evaluations: EvaluationRunner;

  private constructor(
    private readonly modelRuntime: ModelRuntime,
    buildChatRegistry: BuildChatRegistry,
    private readonly toolNames: string[],
    /** The same tools the chat registry adapts, for running outside a conversation. */
    enabledTools: ReadonlyMap<string, EnabledTool>,
    /** QDash's system prompt for chats, as built at startup. */
    private readonly systemPrompt: string,
    modelCompactionOverrides: Readonly<Record<string, CompactionBudget>> = {},
    /** The skills `read_skill` offers, which the user may also invoke as `/skill:name`. */
    private readonly skills: readonly SkillSummary[] = [],
    /** The chat.yaml the models were built from, for the chat model menus. */
    private readonly chatYaml: string = "",
    /** Shared pi-images processor for tool outputs and user-attached images. */
    imageProcessor?: ImageProcessor,
    /** The evaluation.yaml the models were built from, for the evaluation model menus. */
    private readonly evaluationYaml: string | undefined = undefined,
  ) {
    this.stores = new SessionStores(
      modelRuntime,
      buildChatRegistry,
      {
        stateDir: STATE_DIR,
        workDir: WORK_DIR,
        sandboxConfig: SANDBOX_CONFIG,
        modelStreamTimeoutMs: MODEL_STREAM_TIMEOUT_MS,
      },
      modelCompactionOverrides,
      imageProcessor,
    );
    this.evaluations = new EvaluationRunner(modelRuntime, enabledTools, this, {
      workDir: WORK_DIR,
      bundled: BUNDLED,
    });
  }

  /** chat.yaml's chat models in order, each marked by whether its credential is set. */
  async chatModels(): Promise<ChatModelAvailability[]> {
    return chatModelAvailability(this.chatYaml, await this.availableModelIds());
  }

  /** evaluation.yaml's evaluation models in order, each marked by whether its credential is set. */
  async evaluationModels(): Promise<ChatModelAvailability[]> {
    return evaluationModelAvailability(this.evaluationYaml, await this.availableModelIds());
  }

  private async availableModelIds(): Promise<Set<string>> {
    const available = await this.modelRuntime.getAvailable();
    return new Set(available.map((model) => `${model.provider}/${model.id}`));
  }

  /** The skills the chat composer offers after `/`, with their descriptions. */
  chatSkills(): SkillCommand[] {
    return skillCommands(this.skills);
  }

  /** The user's message with a leading `/skill:name` expanded to that skill. */
  expandSkillCommand(message: string): string {
    return expandSkillCommand(message, this.skills);
  }

  /**
   * The system prompt a chat of this user gets, as the model receives it:
   * QDash's own section, then the user's preferences wrapped the way the
   * harness wraps a tagged section. Read-only, for Settings.
   */
  chatSystemPrompt(userInstructions?: string): ChatSystemPrompt {
    return chatSystemPromptOf(this.systemPrompt, this.toolNames, userInstructions);
  }

  /** Load the Pi model catalog and adapt the bundled pi extensions once. */
  static async create(): Promise<SharedRuntime> {
    for (const directory of [STATE_DIR, AGENT_DIR, WORK_DIR]) {
      mkdirSync(directory, { recursive: true });
    }
    if (SANDBOX_CONFIG) {
      console.log(`[agent-runtime] workspace tools: agent-sandbox at ${SANDBOX_CONFIG.socketPath}`);
    } else {
      console.warn("[agent-runtime] workspace tools disabled: AGENT_SANDBOX_SOCKET is not set");
    }

    const configPaths = resolveAgentConfigPaths(
      process.env,
      agentConfigRoot(CONFIG_ROOT, AGENT_DIR, runtimeAssets().agentConfig),
      (message) => console.warn(`[agent-runtime] ${message}`),
      resolveConfigOverrideDir(process.env, CONFIG_ROOT),
    );
    if (configPaths.overrideAgentDir !== undefined) {
      console.log(`[agent-runtime] agent config override: ${configPaths.overrideAgentDir}`);
    }
    const { responseLanguage, thinkingLanguage } = loadLanguageConfig(
      configPaths.configPath,
      configPaths.configOverridePath,
    );
    const loader = createBundledResourceLoader({
      cwd: WORK_DIR,
      agentDir: AGENT_DIR,
      bundled: BUNDLED,
    });
    await loader.reload();
    for (const { path, error } of loader.getExtensions().errors) {
      console.error(`[agent-runtime] extension ${path}: ${error}`);
    }

    const modelFiles = resolveAgentModelFiles(
      process.env,
      configPaths.configPath,
      configPaths.overrideAgentDir,
    );
    console.log(
      `[agent-runtime] agent models: ${modelFiles.profile === undefined ? "default" : `profile ${modelFiles.profile}`} (${modelFiles.chatPath}, ${modelFiles.evaluationPath})`,
    );
    const { path: modelsPath, yaml: modelYaml } = writeModelsConfig(
      modelFiles,
      join(AGENT_DIR, "models.json"),
    );
    const modelRuntime = await ModelRuntime.create({
      modelsPath,
      authPath: join(AGENT_DIR, "auth.json"),
    });
    warnModelsJsonError(modelRuntime);

    const loadedSkills = [...loader.getSkills().skills, ...embeddedSkills(BUNDLED)];
    const skills: SkillSummary[] = loadedSkills
      .filter((skill) => !skill.disableModelInvocation)
      .map((skill) => ({
        name: skill.name,
        description: skill.description,
        filePath: skill.filePath,
        ...("text" in skill ? { text: skill.text } : {}),
      }));
    console.log(
      `[agent-runtime] skills: ${skills.map((skill) => skill.name).join(", ") || "none"}`,
    );

    const extensions = loader.getExtensions().extensions;
    for (const line of describeBundledExtensions(
      BUNDLED,
      EXTENSION_PATHS,
      extensions,
      loadedSkills,
    )) {
      console.log(line);
    }
    // Trusted bundled roots offer every tool they define (see
    // buildQDashExtension); reviewed write names still require approval.
    const localTools = localToolNames(extensions, EXTENSION_PATHS);
    const allowed = new Set<string>([
      ...ALLOWED_TOOL_NAMES,
      ...REVIEWED_WRITE_TOOL_NAMES,
      ...SESSION_GRANTED_WRITE_TOOL_NAMES,
      ...localTools,
    ]);
    const qdashToolNames = [
      ...new Set(
        extensions.flatMap((extension) =>
          [...extension.tools.keys()].filter((name) => allowed.has(name)),
        ),
      ),
    ];
    const guideSkill = skills.find((skill) => skill.name === TOOL_GUIDE_SKILL);
    // Listed in the prompt or marked in the guide, so the model loads them before calling.
    const deferredToolNames = qdashToolNames.filter(isDeferredTool);
    const toolGuide = guideSkill
      ? extractToolGuide(readSkill(guideSkill), qdashToolNames, deferredToolNames)
      : null;
    if (!toolGuide) console.warn("[agent-runtime] no tool guide: qdash skill not found");
    const intentGuide = buildIntentGuide(qdashToolNames, deferredToolNames);
    const localToolGuide = buildLocalToolGuide(extensions, EXTENSION_PATHS, new Set(localTools));

    const classifiers = configureClassifierModels(
      () => readClassifierConfig(configPaths.classifierPath, configPaths.classifierOverridePath),
      modelRuntime,
      process.env,
      console,
    );
    const presentation = configurePresentation(classifiers, console);
    const presentationTools = presentation ? buildPresentationTools(presentation) : [];
    // On-demand classification the model asks for; separate from present_results' layouts.
    const classify = configureClassify(classifiers, console);

    // Built once: the same text every chat gets and Settings shows read-only.
    const systemPrompt = buildSystemPrompt(
      responseLanguage,
      thinkingLanguage,
      skills,
      toolGuide,
      localToolGuide,
      SANDBOX_CONFIG !== undefined,
      presentation ? PRESENTATION_GUIDELINE : null,
      classify ? CLASSIFY_GUIDELINE : null,
      {
        codemode: CODEMODE_GUIDELINE,
        deferredTools: deferredToolsGuideline(
          deferredToolNames,
          new Set([...toolGuideNames(toolGuide), ...toolGuideNames(intentGuide)]),
        ),
        intentGuide,
      },
    );
    const agentExtension = buildAgentExtension(systemPrompt, [
      chartTool,
      uiTool,
      ...presentationTools,
      ...(classify ? [buildClassifyChatTool(classify)] : []),
      askUserTool,
      ...(skills.length ? [buildSkillTool(skills)] : []),
    ]);
    const imageProcessor = createBoundedImageProcessor(
      runtimeAssets().createImages?.() ?? (await createNodePiImages()),
    );
    const chatParts: ChatRegistryParts = {
      extensions,
      modelRuntime,
      workDir: WORK_DIR,
      extensionPaths: EXTENSION_PATHS,
      agent: agentExtension,
      internalCalls: presentation ? PRESENTATION_INTERNAL_CALLS : {},
      codingTools: SANDBOX_CONFIG !== undefined,
      compaction: buildCompactionExtension({ timeoutMs: MODEL_STREAM_TIMEOUT_MS }),
      imageProcessor,
    };
    const buildChatRegistry = (
      connection: QDashConnection,
      userInstructions?: string,
      pageContext?: PageContext,
      options?: { readOnly?: boolean },
    ) => buildChatRegistryFor(chatParts, connection, userInstructions, pageContext, options);
    const toolNames = [
      ...qdashToolNames,
      "render_chart",
      "render_ui",
      ...(presentation ? [PRESENT_TOOL] : []),
      ...(classify ? [CLASSIFY_CHAT_TOOL] : []),
      "ask_user",
      ...(SANDBOX_CONFIG ? WORKSPACE_TOOL_NAMES : []),
      ...(skills.length ? ["read_skill"] : []),
      CODEMODE_TOOL_NAME,
      TOOL_SEARCH_TOOL_NAME,
    ];
    // Pinned definitions first so a trusted one replaces, as in buildQDashExtension.
    const enabledTools = new Map<string, EnabledTool>();
    const trusted = (extension: { path: string }) =>
      isTrustedExtension(extension.path, EXTENSION_PATHS);
    for (const extension of [...extensions].sort(
      (a, b) => Number(trusted(a)) - Number(trusted(b)),
    )) {
      for (const [name, registered] of extension.tools) {
        if (allowed.has(name))
          enabledTools.set(name, { definition: registered.definition, path: extension.path });
      }
    }

    const modelCompactionOverrides = chatCompactionOverrides(
      modelYaml.chatYaml,
      (provider, modelId) => modelRuntime.getModel(provider, modelId),
    );
    return new SharedRuntime(
      modelRuntime,
      buildChatRegistry,
      toolNames,
      enabledTools,
      systemPrompt,
      modelCompactionOverrides,
      skills,
      modelYaml.chatYaml,
      imageProcessor,
      modelYaml.evaluationYaml,
    );
  }

  /**
   * Evaluate one task result's figure without a conversation: evidence from
   * pi-qdash, judgement from pi-qcaleval, QDash's reference in between. The
   * optional model only serves pi-qcaleval's fallback when no calibration VLM
   * is configured.
   */
  evaluateTask(
    request: DirectEvaluateRequest,
    auth: QDashAuth,
    signal?: AbortSignal,
  ): Promise<EvaluateResult> {
    return this.evaluations.evaluateTask(request, auth, signal);
  }

  /** The prompts an evaluation of a task would send, without a figure or a model call. */
  previewEvaluationPrompts(
    request: PromptPreviewRequest,
    auth: QDashAuth,
    signal?: AbortSignal,
  ): Promise<PromptPreview> {
    return this.evaluations.previewEvaluationPrompts(request, auth, signal);
  }

  /** Evaluate one task result the way the chat does, in a throwaway planner conversation. */
  evaluateWithPlanner(
    request: PlannerEvaluateRequest,
    auth: QDashAuth,
    signal?: AbortSignal,
  ): Promise<EvaluateResult> {
    return this.evaluations.evaluateWithPlanner(request, auth, signal);
  }

  /** Stop the model runtime's catalog refreshes and wait for its credential writes in progress. */
  dispose(): Promise<void> {
    return this.modelRuntime.dispose();
  }

  /** Names of the tools the chat agent can actually call. */
  listToolNames(): string[] {
    return [...new Set(this.toolNames)].sort();
  }

  /** Where one steer stands, read from the session's store without opening a harness. */
  steerReceipt(
    ownerId: string,
    sessionId: string,
    projectId: string | undefined,
    requestId: string,
    target: StoreTarget = {},
  ): Promise<SteerOutcome | "wrong_project"> {
    return this.stores.steerReceipt(ownerId, sessionId, projectId, requestId, target);
  }

  /** Where the SQLite store of one owner and store session lives. */
  storePath(ownerId: string, storeSessionId: string): string {
    return this.stores.storePath(ownerId, storeSessionId);
  }

  /** Delete a closed durable store and its workspace, if the store is `generation`. */
  deleteSessionState(
    ownerId: string,
    sessionId: string,
    generation?: string,
  ): Promise<"removed" | "absent" | "stale"> {
    return this.stores.deleteSessionState(ownerId, sessionId, generation);
  }

  /** Open a store only to cancel work in it: no extension, workspace, or QDash connection. */
  openStoreForCleanup(
    ownerId: string,
    storeSessionId: string,
  ): Promise<{ harness: DurableHarness; close(): Promise<void> }> {
    return this.stores.openStoreForCleanup(ownerId, storeSessionId);
  }

  /** Open or recover the SQLite-backed conversation of one user/session; scheduling starts paused. */
  openSession(request: SessionRequest, auth: QDashAuth): Promise<OpenDurableSession> {
    return this.stores.openSession(request, auth);
  }

  /** Fork a branch of a chat at one of its answers, in the chat's store. */
  forkSession(
    request: BranchRequest,
    auth: QDashAuth,
  ): Promise<{ conversationId: ConversationId; created: boolean }> {
    return this.stores.forkSession(request, auth);
  }

  /** How full a chat's model context is, read without a writer. */
  contextSnapshot(request: ContextRequest): Promise<ContextSnapshot> {
    return this.stores.contextSnapshot(request);
  }

  /** Compact an idle chat's context now; the caller holds the store. */
  compactSession(
    request: ContextRequest & { instructions?: string },
    auth: QDashAuth,
  ): Promise<{ compacted: boolean; summary: string | null; context: ContextSnapshot }> {
    return this.stores.compactSession(request, auth);
  }

  /** A brief that continues a chat in a new one, written without changing the chat. */
  handoffBrief(request: ContextRequest & { goal?: string }): Promise<HandoffBrief> {
    return this.stores.handoffBrief(request);
  }
}

export { BACKGROUND_CONTEXT };
