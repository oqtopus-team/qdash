/** The evaluation routes: `/evaluate` and `/evaluation-prompts` (see evaluate.ts). */
import type { IncomingMessage, ServerResponse } from "node:http";

import { EvaluationError } from "../context/evaluate.ts";
import type { SessionRequest } from "../runtime.ts";
import { requestQDashAuth } from "./auth.ts";
import { readJsonBody, sendJson } from "./http.ts";
import type { ServerContext } from "./stores.ts";

interface EvaluateBody {
  task_id?: string;
  question?: string;
  max_figures?: number;
  /** "direct" (default) runs the two tools; "planner" runs a planner turn that calls them. */
  mode?: "direct" | "planner";
  /** The planner in planner mode; in direct mode only pi-qcaleval's fallback model. */
  model?: { provider?: string; name?: string };
  /** The model that qcal_evaluate must use, independent of the planner. */
  evaluation_model?: { provider?: string; name?: string };
  thinking_level?: SessionRequest["thinkingLevel"];
  /** Show the task's labeled example plots before the figure (in-context examples). */
  with_examples?: boolean;
  /** Read this uploaded knowledge draft instead of the task's shared knowledge. */
  knowledge_draft_id?: string;
}

interface PromptPreviewBody {
  task_name?: string;
  with_examples?: boolean;
  context?: string;
  question?: string;
  knowledge_draft_id?: string;
}

/** The knowledge draft a request names, if any. */
function draftIdOf(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

/** The prompts an evaluation of a task would send (see evaluate.ts); no model call. */
export async function handleEvaluationPrompts(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
): Promise<void> {
  const body = await readJsonBody<PromptPreviewBody>(req, ctx.config.maxBodyBytes);
  if (typeof body.task_name !== "string" || !body.task_name.trim()) {
    sendJson(res, 400, { error: "task_name is required" });
    return;
  }
  let auth;
  try {
    auth = requestQDashAuth(req.headers);
  } catch {
    sendJson(res, 401, { error: "QDash user authentication is required" });
    return;
  }
  const controller = new AbortController();
  res.on("close", () => {
    if (!res.writableEnded) controller.abort();
  });
  try {
    const preview = await ctx.runtime.previewEvaluationPrompts(
      {
        taskName: body.task_name,
        withExamples: body.with_examples === true,
        context: typeof body.context === "string" ? body.context : undefined,
        question: typeof body.question === "string" ? body.question : undefined,
        knowledgeDraftId: draftIdOf(body.knowledge_draft_id),
      },
      auth,
      controller.signal,
    );
    sendJson(res, 200, preview);
  } catch (error) {
    if (controller.signal.aborted) return;
    if (error instanceof EvaluationError) {
      sendJson(res, error.status, { error: error.message, stage: error.stage });
      return;
    }
    throw error;
  }
}

/**
 * Evaluate one task result's figure without a planner (see evaluate.ts).
 *
 * Synchronous: the response is the evaluation record, after the calibration
 * VLM has answered. A caller that gives up closes the connection, which
 * aborts the evaluation; concurrency is the caller's to limit.
 */
export async function handleEvaluate(
  ctx: ServerContext,
  req: IncomingMessage,
  res: ServerResponse,
): Promise<void> {
  const body = await readJsonBody<EvaluateBody>(req, ctx.config.maxBodyBytes);
  if (typeof body.task_id !== "string" || !body.task_id.trim()) {
    sendJson(res, 400, { error: "task_id is required" });
    return;
  }
  let auth;
  try {
    auth = requestQDashAuth(req.headers);
  } catch {
    sendJson(res, 401, { error: "QDash user authentication is required" });
    return;
  }
  const controller = new AbortController();
  res.on("close", () => {
    if (!res.writableEnded) controller.abort();
  });
  if (body.mode !== undefined && body.mode !== "direct" && body.mode !== "planner") {
    sendJson(res, 400, { error: "mode must be direct or planner" });
    return;
  }
  ctx.load.evaluating += 1;
  try {
    const request = {
      taskId: body.task_id,
      question: typeof body.question === "string" ? body.question : undefined,
      maxFigures: body.max_figures,
      withExamples: body.with_examples === true,
      knowledgeDraftId: draftIdOf(body.knowledge_draft_id),
      provider: body.model?.provider,
      modelName: body.model?.name,
      evaluationProvider: body.evaluation_model?.provider,
      evaluationModelName: body.evaluation_model?.name,
      thinkingLevel: body.thinking_level,
    };
    const result =
      body.mode === "planner"
        ? await ctx.runtime.evaluateWithPlanner(request, auth, controller.signal)
        : await ctx.runtime.evaluateTask(request, auth, controller.signal);
    sendJson(res, 200, result);
  } catch (error) {
    if (controller.signal.aborted) {
      console.warn(`[agent-runtime] evaluation of ${body.task_id} abandoned by the caller`);
      return;
    }
    if (error instanceof EvaluationError) {
      console.warn(
        `[agent-runtime] evaluation of ${body.task_id} failed at ${error.stage}: ${error.message}`,
      );
      sendJson(res, error.status, { error: error.message, stage: error.stage });
      return;
    }
    throw error;
  } finally {
    ctx.load.evaluating -= 1;
  }
}
