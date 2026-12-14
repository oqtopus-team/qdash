/**
 * The registry one chat session runs with: QDash's tools, the agent's own
 * tools and prompt, the user's preferences, the open page, the workspace
 * tools, and Code Mode with the tool policy. SharedRuntime builds the parts
 * that are the same for every chat once; this assembles them per session, so
 * tests can run the same assembly.
 */

import type {
  ModelRuntime,
  ToolDefinition as CodingAgentTool,
} from "@earendil-works/pi-coding-agent";
import {
  createRegistry,
  defineExtension,
  section,
  type Extension,
  type ToolRegistration,
} from "@earendil-works/pi-durable";
import { createFitImagesExtension } from "@earendil-works/pi-durable/images/fit";
import { createCodingTools, type ImageProcessor } from "@earendil-works/pi-durable/tools";

import type { QDashConnection } from "../server/auth.ts";
import {
  buildCodemodeExtensions,
  createCodemodeSandbox,
  modelOnlyTools,
  type InternalCalls,
} from "../tools/codemode.ts";
import { buildQDashExtension, type QDashWriteTools } from "../durable/durable-tools.ts";
import {
  buildPageContextSection,
  buildProposeCodeEditTool,
  editorOf,
  PAGE_SECTION,
  type PageContext,
} from "../context/page-context.ts";
import { buildUserInstructionsSection } from "../context/prompt.ts";

/** Section key of the user's preferences in the system prompt. */
export const USER_PREFERENCES_SECTION = "user-preferences";

/** Section key naming the conversation's model in the system prompt, as Pi's coding agent does. */
export const MODEL_SECTION = "model";

/**
 * The `model` section text, in Pi's own wording (pi-coding-agent 1.9.1): some
 * models, such as Qwen4, reason far less on agent turns when the prompt does
 * not name them.
 */
export function renderModelSection(model: { id: string; name: string; provider: string }): string {
  const details =
    model.name === model.id
      ? `provider: ${model.provider}`
      : `id: ${model.id}, provider: ${model.provider}`;
  return `You are powered by the model ${model.name} (${details}).`;
}

/**
 * The `model` section for the model each request resolves to, so it follows a
 * model switch. A model missing from the catalog is named by its ID; without a
 * model the section is left out.
 */
function buildModelExtension(modelRuntime: Pick<ModelRuntime, "getModel">): Extension {
  return defineExtension({
    name: "qdash-model",
    sections: [
      section(MODEL_SECTION, ({ agent }) => {
        if (!agent.model) return undefined;
        const { provider, modelId } = agent.model;
        const model = modelRuntime.getModel(provider, modelId);
        return renderModelSection({ id: modelId, name: model?.name ?? modelId, provider });
      }),
    ],
  });
}

/**
 * The agent's own tools with QDash's system prompt. They render in the chat
 * or end the turn, so they are model-only, except an internal tool that
 * already names its callers (present_results' classifier).
 */
export function buildAgentExtension(
  systemPrompt: string,
  tools: readonly ToolRegistration[],
): Extension {
  return modelOnlyTools(
    defineExtension({
      name: "qdash-agent",
      sections: [section("qdash-agent", () => systemPrompt, { tag: false })],
      tools: [...tools],
    }),
  );
}

/** What every chat registry is built from. */
export interface ChatRegistryParts {
  extensions: ReadonlyArray<{
    path?: string;
    tools?: Map<string, { definition: CodingAgentTool }>;
  }>;
  modelRuntime: ModelRuntime;
  workDir: string;
  /** Bundled roots trusted as a whole, as `buildQDashExtension` takes them. */
  extensionPaths: readonly string[];
  /** From `buildAgentExtension`. */
  agent: Extension;
  /** Internal tools of `agent` with the tools that may call them. */
  internalCalls: InternalCalls;
  /** The workspace's read/write/edit/bash, when there is a workspace. */
  codingTools: boolean;
  /** From `buildCompactionExtension`: the summarizer chats compact with. */
  compaction?: Extension;
  /** Validates, orients, converts, and resizes images returned by tools so oversized or damaged images never poison a conversation. */
  imageProcessor?: ImageProcessor;
}

export interface ChatRegistry {
  registry: ReturnType<typeof createRegistry>;
  writeTools: QDashWriteTools;
  /** Resources the registry's tools hold for the session, such as the Code Mode sandbox. */
  close(): Promise<void>;
}

/**
 * The registry of one chat session with the signed-in user's `connection`.
 *
 * `readOnly` leaves every QDash write tool out of the registry (see
 * `buildQDashExtension`), so the turn cannot write to QDash or measure.
 */
export function buildChatRegistry(
  parts: ChatRegistryParts,
  connection: QDashConnection,
  userInstructions?: string,
  pageContext?: PageContext,
  options: { readOnly?: boolean } = {},
): ChatRegistry {
  const registry = createRegistry();
  const qdash = buildQDashExtension(
    parts.extensions,
    parts.modelRuntime,
    parts.workDir,
    connection,
    parts.extensionPaths,
    { readOnly: options.readOnly === true },
  );
  registry.install(qdash.extension);
  registry.install(parts.agent);
  if (parts.compaction) registry.install(parts.compaction);
  // After QDash's own rules, so they come first and the user's preferences
  // read as adjustments to them.
  const preferences = buildUserInstructionsSection(userInstructions);
  if (preferences) {
    registry.install(
      defineExtension({
        name: "qdash-user-preferences",
        sections: [section(USER_PREFERENCES_SECTION, () => preferences)],
      }),
    );
  }
  // The page the user has open, after their preferences; on the Workflow editor,
  // the metric script editor or an editable dashboard it brings the edit
  // tool, which proposes and never saves.
  const pageSection = buildPageContextSection(pageContext);
  const editor = editorOf(pageContext);
  if (pageSection) {
    registry.install(
      modelOnlyTools(
        defineExtension({
          name: PAGE_SECTION,
          sections: [section(PAGE_SECTION, () => pageSection)],
          tools: editor && pageContext ? [buildProposeCodeEditTool(editor, pageContext.path)] : [],
        }),
      ),
    );
  }
  // The model the request goes to, after the page as in Pi's prompt order
  // (project context and skills, then the model).
  registry.install(buildModelExtension(parts.modelRuntime));
  // The workspace's read/write/edit/bash, which run in the agent-sandbox
  // container through the environment `openSession` gives the harness.
  // The model calls them; Code Mode scripts do not.
  if (parts.codingTools) {
    registry.install(
      modelOnlyTools(
        createCodingTools(parts.imageProcessor ? { images: parts.imageProcessor } : undefined),
      ),
    );
  }
  // Code Mode, tool_search, and the hooks that keep scripts to the audited
  // read-only tools and internal tools to their callers. One sandbox per
  // open session.
  const sandbox = createCodemodeSandbox();
  const policy = {
    nestedTools: qdash.nestedTools,
    deferredTools: qdash.deferredTools,
    internalCalls: parts.internalCalls,
  };
  for (const extension of buildCodemodeExtensions(sandbox, policy)) registry.install(extension);
  // Installed last so earlier hooks see unfitted results while every top-level
  // tool output committed for the model respects its image limits.
  if (parts.imageProcessor) registry.install(createFitImagesExtension(parts.imageProcessor));
  return { registry, writeTools: qdash.writeTools, close: () => sandbox.close() };
}
