/**
 * Evaluations of one task result outside a chat: direct (the evidence and evaluation tools run
 * in turn) or planner (a throwaway conversation calls them). `SharedRuntime` (runtime.ts) owns
 * one `EvaluationRunner` and delegates its evaluation methods here.
 */
import { randomUUID } from "node:crypto";

import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";
import type { Api, Model } from "@earendil-works/pi-ai";
import type {
  ModelRuntime,
  ToolDefinition as CodingAgentTool,
} from "@earendil-works/pi-coding-agent";

import {
  answerText,
  type OpenDurableSession,
  type SessionRequest,
  type ThinkingLevel,
} from "../chat/session-api.ts";
import { extensionPackage } from "../config/bundled-extensions.ts";
import { PROVIDER_ALIASES } from "../config/models-config.ts";
import { runCodingAgentTool } from "../durable/durable-tools.ts";
import { formatSettledDetail } from "../presentation/events.ts";
import { createQDashConnection, type QDashAuth, type QDashConnection } from "../server/auth.ts";
import {
  EVALUATION_TOOL,
  EVIDENCE_TOOL,
  EvaluationError,
  draftKnowledge,
  evaluateTask,
  plannerInstruction,
  previewEvaluationPrompts,
  plannerOutcome,
  recordFromDetails,
  type EvaluateRequest,
  type EvaluateResult,
  type PromptPreview,
  type PromptPreviewRequest,
  type ToolRun,
} from "./evaluate.ts";
import {
  examplesOf,
  fetchKnowledgeDraft,
  fetchTaskKnowledgeResponse,
  renderReference,
} from "./knowledge-context.ts";
import type { TaskKnowledgeLike } from "./knowledge-context.ts";

/** An enabled extension tool and the file that defines it. */
export interface EnabledTool {
  definition: CodingAgentTool;
  path?: string;
}

/** A direct evaluation: the optional model only serves pi-qcaleval's fallback. */
export type DirectEvaluateRequest = EvaluateRequest & {
  provider?: string;
  modelName?: string;
  evaluationProvider?: string;
  evaluationModelName?: string;
};

/** A planner evaluation: the planner's model is required. */
export type PlannerEvaluateRequest = DirectEvaluateRequest & { thinkingLevel?: ThinkingLevel };

/** The chat sessions a planner evaluation opens and removes again. */
export interface EvaluationSessions {
  openSession(request: SessionRequest, auth: QDashAuth): Promise<OpenDurableSession>;
  deleteSessionState(ownerId: string, sessionId: string): Promise<unknown>;
}

/** Where an evaluation reads its knowledge: an uploaded draft when named, else the task's shared knowledge. */
function knowledgeSource(
  connection: QDashConnection,
  draftId: string | undefined,
  signal?: AbortSignal,
) {
  if (draftId) return draftKnowledge(() => fetchKnowledgeDraft(connection, draftId, signal));
  // One knowledge request per task serves both the reference and the examples.
  const responses = new Map<string, Promise<TaskKnowledgeLike | undefined>>();
  const load = (taskName: string) => {
    let pending = responses.get(taskName);
    if (!pending) {
      pending = fetchTaskKnowledgeResponse(connection, taskName, signal);
      responses.set(taskName, pending);
    }
    return pending;
  };
  return {
    fetchKnowledge: async (taskName: string) => {
      const knowledge = await load(taskName);
      return knowledge ? renderReference(knowledge) : undefined;
    },
    fetchExamples: async (taskName: string) => {
      const knowledge = await load(taskName);
      return knowledge ? examplesOf(knowledge) : [];
    },
  };
}

/** Runs evaluations with the runtime's models and enabled tools. */
export class EvaluationRunner {
  constructor(
    private readonly modelRuntime: ModelRuntime,
    /** The same tools the chat registry adapts, for running outside a conversation. */
    private readonly enabledTools: ReadonlyMap<string, EnabledTool>,
    private readonly sessions: EvaluationSessions,
    private readonly config: { workDir: string; bundledPaths: readonly string[] },
  ) {}

  /** A configured model named by the request, or none when the request names none. */
  private resolveModel(
    provider: string | undefined,
    modelName: string | undefined,
  ): Model<Api> | undefined {
    if (!provider && !modelName) return undefined;
    if (!provider || !modelName) {
      throw new EvaluationError("request", "model needs both provider and name", 400);
    }
    const providerId = PROVIDER_ALIASES[provider] ?? provider;
    const model = this.modelRuntime.getModel(providerId, modelName);
    if (!model) {
      throw new EvaluationError(
        "request",
        `unknown model ${providerId}/${modelName}: not declared in chat.yaml or evaluation.yaml`,
        400,
      );
    }
    return model;
  }

  /** Resolve an optional request pair into qcal_evaluate's `provider/modelId` form. */
  private resolveModelSpec(
    provider: string | undefined,
    modelName: string | undefined,
  ): string | undefined {
    const model = this.resolveModel(provider, modelName);
    return model ? `${model.provider}/${model.id}` : undefined;
  }

  /**
   * Evaluate one task result's figure without a conversation: evidence from
   * pi-qdash, judgement from pi-qcaleval, QDash's reference in between. The
   * optional model only serves pi-qcaleval's fallback when no calibration VLM
   * is configured.
   */
  async evaluateTask(
    request: DirectEvaluateRequest,
    auth: QDashAuth,
    signal?: AbortSignal,
  ): Promise<EvaluateResult> {
    const evidence = this.enabledTools.get(EVIDENCE_TOOL);
    const evaluation = this.enabledTools.get(EVALUATION_TOOL);
    if (!evidence || !evaluation) {
      const missing = [!evidence && EVIDENCE_TOOL, !evaluation && EVALUATION_TOOL].filter(Boolean);
      throw new EvaluationError(
        "request",
        `evaluation tools not loaded: ${missing.join(", ")}`,
        503,
      );
    }
    const model = this.resolveModel(request.provider, request.modelName);
    const evaluationModel = this.resolveModelSpec(
      request.evaluationProvider,
      request.evaluationModelName,
    );
    const connection = await createQDashConnection(auth);
    try {
      return await evaluateTask(
        { ...request, evaluationModel },
        {
          runTool: async (name, args) => {
            const tool = this.enabledTools.get(name);
            if (!tool) throw new EvaluationError("request", `tool ${name} is not enabled`, 503);
            return (await runCodingAgentTool(
              tool.definition,
              `evaluate:${randomUUID()}`,
              args,
              signal,
              this.modelRuntime,
              this.config.workDir,
              connection,
              model,
            )) as ToolRun;
          },
          ...knowledgeSource(connection, request.knowledgeDraftId, signal),
          evaluator: evaluation.path
            ? extensionPackage(evaluation.path, this.config.bundledPaths)
            : undefined,
        },
      );
    } finally {
      await connection.close();
    }
  }

  /**
   * The prompts an evaluation of a task would send, built the way a direct
   * evaluation builds them (QDash's reference and examples, the evaluator's
   * templates) but without a figure or a model call.
   */
  async previewEvaluationPrompts(
    request: PromptPreviewRequest,
    auth: QDashAuth,
    signal?: AbortSignal,
  ): Promise<PromptPreview> {
    const evaluation = this.enabledTools.get(EVALUATION_TOOL);
    if (!evaluation) {
      throw new EvaluationError("request", `evaluation tools not loaded: ${EVALUATION_TOOL}`, 503);
    }
    const connection = await createQDashConnection(auth);
    try {
      return await previewEvaluationPrompts(request, {
        runTool: async (name, args) => {
          const tool = this.enabledTools.get(name);
          if (!tool) throw new EvaluationError("request", `tool ${name} is not enabled`, 503);
          return (await runCodingAgentTool(
            tool.definition,
            `preview:${randomUUID()}`,
            args,
            signal,
            this.modelRuntime,
            this.config.workDir,
            connection,
            undefined,
          )) as ToolRun;
        },
        ...knowledgeSource(connection, request.knowledgeDraftId, signal),
      });
    } finally {
      await connection.close();
    }
  }

  /**
   * Evaluate one task result the way the chat does: a planner turn in a
   * throwaway conversation, told to summarise the result and judge its figure.
   * The record comes from the `qcal_evaluate` result the durable wrapper
   * stamped (see evaluate.ts), so it has the same shape as a direct
   * evaluation, plus what the planner did and answered. The conversation's
   * state is removed afterwards.
   */
  async evaluateWithPlanner(
    request: PlannerEvaluateRequest,
    auth: QDashAuth,
    signal?: AbortSignal,
  ): Promise<EvaluateResult> {
    if (!request.provider || !request.modelName) {
      throw new EvaluationError("request", "planner mode needs a model provider and name", 400);
    }
    if (request.knowledgeDraftId) {
      // The planner's qcal_evaluate call is filled with the shared knowledge.
      throw new EvaluationError(
        "request",
        "a knowledge draft can only be evaluated in direct mode",
        400,
      );
    }
    this.resolveModel(request.provider, request.modelName);
    const evaluationModel = this.resolveModelSpec(
      request.evaluationProvider,
      request.evaluationModelName,
    );
    const evaluation = this.enabledTools.get(EVALUATION_TOOL);
    if (!evaluation) {
      throw new EvaluationError("request", `evaluation tools not loaded: ${EVALUATION_TOOL}`, 503);
    }
    const ownerId = "evaluation";
    const sessionId = `planner-${randomUUID()}`;
    const started = Date.now();
    const opened = await this.sessions.openSession(
      {
        ownerId,
        sessionId,
        message: "",
        provider: request.provider,
        modelName: request.modelName,
        thinkingLevel: request.thinkingLevel,
      },
      auth,
    );
    try {
      const { conversation } = opened;
      const onAbort = () => void conversation.abort(BACKGROUND_CONTEXT);
      signal?.addEventListener("abort", onAbort, { once: true });
      let settled;
      try {
        const submission = await conversation.submit(
          {
            type: "input",
            content: plannerInstruction(
              request.taskId,
              request.question,
              request.withExamples,
              evaluationModel,
            ),
          },
          BACKGROUND_CONTEXT,
        );
        settled = await submission.wait(BACKGROUND_CONTEXT);
      } finally {
        signal?.removeEventListener("abort", onAbort);
      }
      const view = await conversation.context(BACKGROUND_CONTEXT);
      const outcome = plannerOutcome(view.entries);
      const answer =
        settled.status === "done" && settled.type === "input"
          ? await answerText(conversation, settled.answer)
          : "";
      if (outcome.error) throw new EvaluationError("evaluation", outcome.error);
      if (!outcome.details) {
        const why =
          settled.status === "done"
            ? `the planner did not call ${EVALUATION_TOOL}${answer ? `: ${answer.slice(0, 300)}` : ""}`
            : `planner turn ${settled.reason}${formatSettledDetail(settled.detail)}`;
        throw new EvaluationError("evaluation", why);
      }
      const usedModel = (outcome.details as Record<string, unknown>).model as
        | { provider?: unknown; modelId?: unknown }
        | undefined;
      const usedModelSpec =
        typeof usedModel?.provider === "string" && typeof usedModel.modelId === "string"
          ? `${usedModel.provider}/${usedModel.modelId}`
          : undefined;
      if (evaluationModel && usedModelSpec !== evaluationModel) {
        throw new EvaluationError(
          "evaluation",
          `${EVALUATION_TOOL} used ${usedModelSpec ?? "no model"}; requested ${evaluationModel}`,
        );
      }
      const providerId = PROVIDER_ALIASES[request.provider] ?? request.provider;
      return recordFromDetails(request.taskId, outcome.details, {
        mode: "planner",
        usage: outcome.usage,
        evaluator: evaluation.path
          ? extensionPackage(evaluation.path, this.config.bundledPaths)
          : undefined,
        planner: {
          model: `${providerId}/${request.modelName}`,
          answer,
          tool_calls: outcome.toolCalls,
          duration_ms: Date.now() - started,
        },
      });
    } finally {
      try {
        await opened.close();
      } finally {
        await this.sessions.deleteSessionState(ownerId, sessionId);
      }
    }
  }
}
