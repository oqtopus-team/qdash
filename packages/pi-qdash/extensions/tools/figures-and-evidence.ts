/** QDash calibration figure tools and the qcal evidence bundle for pi-qcaleval. */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

import { errorText } from "../lib/connection/errors.js";
import { analyzePlotlyFigure, figureAnalysisText } from "../lib/figures/figure-analysis.js";
import {
  fetchFigureDetails,
  figureComponent,
  figureResultText,
  isVisionImageType,
  mediaTypeForPath,
  type FigureDetails,
} from "../lib/figures/figures.js";
import {
  qcalContextText,
  recordedParameters,
  sweepsOf,
  type RecordedParameter,
  type Sweep,
} from "../lib/qcal/qcal-evidence.js";
import type {
  DownloadedFile,
  QDashConnection,
  TaskResultFigureOptions,
  TaskResultResponse,
} from "../lib/connection/qdash-connection.js";
import { defaultChipId, makeClient, requireValue } from "../lib/connection/qdash-client.js";
import { arrayFromPayload, firstString } from "../lib/render/payload.js";
import { boxed } from "../lib/render/render.js";
import { toFigureToolResult, toTextToolResult } from "../lib/query/results.js";
import { connectionParams } from "../lib/query/tool-params.js";

type TaskResultFigureFile = DownloadedFile & {
  path: string;
  figurePaths: string[];
  jsonFigurePaths: string[];
};

/** A figure of a task result already read, selected as `client.getTaskResultFigure` selects it. */
async function taskResultFigure(
  client: QDashConnection,
  taskId: string,
  task: Pick<TaskResultResponse, "figure_path" | "json_figure_path">,
  options: TaskResultFigureOptions = {},
): Promise<TaskResultFigureFile> {
  const figurePaths = task.figure_path;
  const jsonFigurePaths = task.json_figure_path;
  const paths = options.preferJson && jsonFigurePaths.length > 0 ? jsonFigurePaths : figurePaths;
  const index = options.index ?? 0;
  const path = paths[index];
  if (!path) throw new Error(`No figure at index ${index} for task result '${taskId}'`);
  const file = await client.getExecutionFigure(path);
  return { ...file, path, figurePaths, jsonFigurePaths };
}

type CalibrationEvidence = {
  id?: string;
  source: string;
  target?: Record<string, unknown>;
  task?: Record<string, unknown>;
  metrics?: Record<string, number | string | boolean | null>;
  parameters?: Record<string, number | string | boolean | null>;
  /** The run parameters as recorded, with units and value types. */
  runParameters?: Record<string, RecordedParameter>;
  /** The calibration inputs as recorded (previous values), with units. */
  inputParameters?: Record<string, RecordedParameter>;
  /** The output parameters as recorded (fitted results), with units. */
  metricRecords?: Record<string, RecordedParameter>;
  /** The swept parameters among them: the axes the plot was taken along. */
  sweeps?: Sweep[];
  resultJson?: unknown;
  figures?: Array<Record<string, unknown>>;
  logs?: string[];
  notes?: string;
  history?: Array<Record<string, unknown>>;
};

function parameterValueRecord(value: unknown): Record<string, number | string | boolean | null> {
  const output: Record<string, number | string | boolean | null> = {};
  const input = value && typeof value === "object" ? (value as Record<string, unknown>) : {};
  for (const [key, raw] of Object.entries(input)) {
    const object = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : undefined;
    const candidate = object && "value" in object ? object.value : raw;
    if (
      typeof candidate === "number" ||
      typeof candidate === "string" ||
      typeof candidate === "boolean" ||
      candidate === null
    )
      output[key] = candidate;
  }
  return output;
}

/**
 * The evidence text, used as the context of `qcal_evaluate`: the task, the
 * target, the sweep and the run settings. Fitted results and calibration
 * inputs are left out unless asked for, since the evaluation model is meant
 * to read them off the plot.
 */
function qcalEvidenceText(
  evidence: CalibrationEvidence,
  include: { inputs?: boolean; metrics?: boolean } = {},
): string {
  return qcalContextText({
    taskName: typeof evidence.task?.name === "string" ? evidence.task.name : undefined,
    status: typeof evidence.task?.status === "string" ? evidence.task.status : undefined,
    targetKind: typeof evidence.target?.kind === "string" ? evidence.target.kind : undefined,
    targetId: typeof evidence.target?.id === "string" ? evidence.target.id : undefined,
    chipId: typeof evidence.target?.chipId === "string" ? evidence.target.chipId : undefined,
    runParameters: evidence.runParameters ?? {},
    ...(include.inputs ? { inputParameters: recordedParameters(evidence.inputParameters) } : {}),
    ...(include.metrics ? { metrics: recordedParameters(evidence.metricRecords) } : {}),
    message: typeof evidence.task?.message === "string" ? evidence.task.message : undefined,
  });
}

export function registerFigureAndEvidenceTools(pi: Pick<ExtensionAPI, "registerTool">): void {
  pi.registerTool({
    name: "qdash_recent_calibration_figure",
    label: "QDash Recent Calibration Figure",
    description: "Fetch and render a figure from a recent calibration result without requiring a task ID.",
    promptSnippet: "Show a recent QDash calibration experiment image",
    promptGuidelines: [
      "Use qdash_recent_calibration_figure when the user asks to see recent calibration images and has not provided a task ID.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      chipId: Type.Optional(Type.String()),
      taskIndex: Type.Optional(Type.Number({ description: "Recent task index, newest first. Defaults to 0." })),
      figureIndex: Type.Optional(Type.Number({ description: "Figure index within the selected task. Defaults to 0." })),
      withinHours: Type.Optional(Type.Number()),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        chipId?: string;
        taskIndex?: number;
        figureIndex?: number;
        withinHours?: number;
      },
    ) {
      const client = await makeClient(params);
      const chipId = await defaultChipId(client, params.chipId);
      const end = new Date();
      const start = new Date(end.getTime() - (params.withinHours ?? 168) * 3600_000);
      const payload = await client.listTaskResults({
        chipId,
        startFrom: start.toISOString(),
        startTo: end.toISOString(),
        limit: 50,
      });
      const tasks = arrayFromPayload(payload).filter(
        (item): item is Record<string, unknown> => Boolean(item) && typeof item === "object",
      );
      const task = tasks[params.taskIndex ?? 0];
      const taskId = task && firstString(task, ["task_id", "taskId"]);
      if (!taskId) throw new Error("No recent calibration task result with a task ID was found");
      const taskName = firstString(task, ["task_name", "taskName", "name"]);
      const figureIndex = params.figureIndex ?? 0;
      const file: TaskResultFigureFile = await client.getTaskResultFigure(taskId, { index: figureIndex });
      const bytes = Buffer.from(file.data);
      const mediaType = file.mediaType || mediaTypeForPath(file.path ?? "");
      const details: FigureDetails = {
        tool: "qdash_recent_calibration_figure",
        taskId,
        ...(taskName ? { taskName } : {}),
        figureIndex,
        path: file.path ?? "",
        mediaType,
        sizeBytes: bytes.byteLength,
        figurePaths: file.figurePaths ?? [],
        jsonFigurePaths: file.jsonFigurePaths ?? [],
      };
      if (isVisionImageType(mediaType)) details.base64 = bytes.toString("base64");
      else details.text = bytes.toString("utf8");
      return toFigureToolResult(figureResultText(details), details, { task, selectedPath: details.path }, details);
    },
    renderResult(result, _options, theme) {
      return figureComponent(result.details, theme);
    },
  });

  pi.registerTool({
    name: "qdash_get_figure",
    label: "QDash Get Figure",
    description:
      "Fetch a QDash calibration figure by the path a task result lists and render images in interactive TUI.",
    promptSnippet: "Fetch and render a QDash calibration figure image or JSON figure by path",
    promptGuidelines: [
      "Use qdash_get_figure when the user asks to inspect a calibration figure path from a task result or execution.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      path: Type.String({ description: "Figure path as listed in figure_path or json_figure_path" }),
    }),
    async execute(_toolCallId, params: { profile?: string; configPath?: string; useEnv?: boolean; path: string }) {
      const client = await makeClient(params);
      const details = await fetchFigureDetails(client, params.path);
      return toFigureToolResult(figureResultText(details), details, { path: params.path }, details);
    },
    renderResult(result, _options, theme) {
      return figureComponent(result.details, theme);
    },
  });

  pi.registerTool({
    name: "qdash_get_task_figures",
    label: "QDash Get Task Figures",
    description: "Fetch figure paths from a QDash task result and render one selected figure in interactive TUI.",
    promptSnippet: "Fetch and render calibration figures associated with a QDash task result",
    promptGuidelines: ["Use qdash_get_task_figures after inspecting a task result with figure_path/json_figure_path."],
    parameters: Type.Object({
      ...connectionParams,
      taskId: Type.String(),
      index: Type.Optional(Type.Number({ description: "Figure index to fetch. Defaults to 0." })),
      preferJson: Type.Optional(
        Type.Boolean({ description: "Fetch json_figure_path instead of figure_path when available." }),
      ),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        taskId: string;
        index?: number;
        preferJson?: boolean;
      },
    ) {
      const client = await makeClient(params);
      try {
        // The task result is read once for its figure paths and its task name,
        // which evaluation hydration uses to keep figures with their task.
        const task = await client.getTaskResult(params.taskId);
        const file = await taskResultFigure(client, params.taskId, task, {
          index: params.index,
          preferJson: params.preferJson,
        });
        const taskName = task.task_name || undefined;
        const bytes = Buffer.from(file.data);
        const mediaType = file.mediaType || mediaTypeForPath(file.path ?? "");
        const details: FigureDetails = {
          tool: "qdash_get_task_figures",
          taskId: params.taskId,
          ...(taskName ? { taskName } : {}),
          figureIndex: params.index ?? 0,
          path: file.path ?? "",
          mediaType,
          sizeBytes: bytes.byteLength,
          figurePaths: file.figurePaths ?? [],
          jsonFigurePaths: file.jsonFigurePaths ?? [],
        };
        if (isVisionImageType(mediaType)) details.base64 = bytes.toString("base64");
        else details.text = bytes.toString("utf8");
        return toFigureToolResult(
          figureResultText(details),
          details,
          {
            taskId: params.taskId,
            figurePaths: details.figurePaths,
            jsonFigurePaths: details.jsonFigurePaths,
            selectedPath: details.path,
          },
          details,
        );
      } catch (error) {
        const details: FigureDetails = {
          tool: "qdash_get_task_figures",
          taskId: params.taskId,
          path: "",
          mediaType: "",
          sizeBytes: 0,
        };
        return toFigureToolResult(
          boxed("QDash Task Figures", [`task ${params.taskId}`, "", errorText(error)]).join("\n"),
          details,
          { taskId: params.taskId, error: errorText(error) },
          details,
        );
      }
    },
    renderResult(result, _options, theme) {
      return figureComponent(result.details, theme);
    },
  });

  pi.registerTool({
    name: "qdash_analyze_figure_json",
    label: "QDash Analyze Figure JSON",
    description:
      "Read-only helper that fetches a Plotly JSON calibration figure and summarizes numeric traces for agentic diagnosis.",
    promptSnippet: "Analyze QDash calibration figure JSON traces without changing parameters",
    promptGuidelines: [
      "Use qdash_analyze_figure_json when a calibration figure has json_figure_path and you need numeric evidence from scatter or heatmap traces.",
      "Treat the output as evidence for a skill/runbook decision; do not commit/apply parameters from this analysis alone.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      path: Type.Optional(
        Type.String({ description: "JSON figure path as listed in json_figure_path. If omitted, taskId is required." }),
      ),
      taskId: Type.Optional(Type.String({ description: "Task result ID used to select json_figure_path." })),
      index: Type.Optional(Type.Number({ description: "JSON figure index for taskId selection. Defaults to 0." })),
      includeData: Type.Optional(
        Type.Boolean({ description: "Include parsed Plotly JSON in structured data. Defaults to false." }),
      ),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        path?: string;
        taskId?: string;
        index?: number;
        includeData?: boolean;
      },
    ) {
      const client = await makeClient(params);
      let path = params.path;
      let text = "";
      if (path) {
        const details = await fetchFigureDetails(client, path);
        text = details.text ?? "";
      } else {
        const taskId = requireValue(params.taskId, "taskId");
        const file: TaskResultFigureFile = await client.getTaskResultFigure(taskId, {
          index: params.index,
          preferJson: true,
        });
        path = file.path;
        text = Buffer.from(file.data).toString("utf8");
      }
      const figure = JSON.parse(text) as unknown;
      const analysis = analyzePlotlyFigure(path ?? "", figure, params.taskId);
      return toTextToolResult(
        figureAnalysisText(analysis),
        { analysis, figure: params.includeData ? figure : undefined },
        { tool: "qdash_analyze_figure_json", path, data: analysis },
      );
    },
  });

  pi.registerTool({
    name: "qdash_build_qcal_evidence",
    label: "QDash Build QCal Evidence",
    description:
      "Summarize a QDash task result (target, sweep and run settings) as evidence for pi-qcaleval's qcal_evaluate, returning the task figure as image content. Fitted results are left out unless includeMetrics is set.",
    promptSnippet: "Summarize a QDash calibration task result as evidence for qcal_evaluate",
    promptGuidelines: [
      "Use qdash_build_qcal_evidence before qcal_evaluate when the user asks to evaluate a QDash calibration task with pi-qcaleval; pass the returned summary as the context of qcal_evaluate.",
      "qdash_build_qcal_evidence is read-only and only converts QDash data into a generic evidence bundle; it does not evaluate, execute, commit, or apply calibration parameters.",
      "The task figure comes back as image content, so qcal_evaluate can follow directly without fetching the figure again; treat the evaluation as advisory evidence.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      taskId: Type.String(),
      includeFigures: Type.Optional(
        Type.Boolean({ description: "Embed task image figures as data URLs. Defaults to true." }),
      ),
      includeFigureAnalysis: Type.Optional(
        Type.Boolean({
          description: "Analyze Plotly JSON figures and include summaries/warnings in notes. Defaults to true.",
        }),
      ),
      maxFigures: Type.Optional(Type.Number({ description: "Maximum image figures to embed. Defaults to 1." })),
      includeRawTaskResult: Type.Optional(
        Type.Boolean({ description: "Include the full raw task result in resultJson. Defaults to false." }),
      ),
      includeInputs: Type.Optional(
        Type.Boolean({
          description:
            "Add the calibration inputs (previous values) to the evidence text. Defaults to false: the evaluation model reads the plot.",
        }),
      ),
      includeMetrics: Type.Optional(
        Type.Boolean({
          description:
            "Add the fitted output parameters to the evidence text. Defaults to false: the evaluation model reads the plot.",
        }),
      ),
    }),
    async execute(
      _toolCallId,
      params: {
        profile?: string;
        configPath?: string;
        useEnv?: boolean;
        taskId: string;
        includeFigures?: boolean;
        includeFigureAnalysis?: boolean;
        maxFigures?: number;
        includeRawTaskResult?: boolean;
        includeInputs?: boolean;
        includeMetrics?: boolean;
      },
    ) {
      const client = await makeClient(params);
      const task = await client.getTaskResult(params.taskId);
      const figures: Array<Record<string, unknown>> = [];
      const images: Array<{ type: "image"; data: string; mimeType: string }> = [];
      // The figure index of each embedded image, so qcal_evaluate can target one by `figure_index`.
      const imageIndices: number[] = [];
      const notes: string[] = [];
      const figurePaths = task.figure_path;
      const jsonFigurePaths = task.json_figure_path;

      if (params.includeFigureAnalysis !== false) {
        const limit = Math.min(jsonFigurePaths.length, params.maxFigures ?? 1);
        for (let index = 0; index < limit; index += 1) {
          try {
            const file: TaskResultFigureFile = await client.getTaskResultFigure(params.taskId, {
              index,
              preferJson: true,
            });
            const figure = JSON.parse(Buffer.from(file.data).toString("utf8")) as unknown;
            const analysis = analyzePlotlyFigure(file.path ?? jsonFigurePaths[index] ?? "", figure, params.taskId);
            notes.push(`Figure JSON analysis #${index + 1}:`, ...analysis.summaries.map((line) => `- ${line}`));
            if (analysis.warnings.length) notes.push("Warnings:", ...analysis.warnings.map((line) => `- ${line}`));
            figures.push({ path: file.path ?? jsonFigurePaths[index], role: "plotly", data: figure });
          } catch (error) {
            notes.push(`Figure JSON analysis #${index + 1} failed: ${errorText(error)}`);
          }
        }
      }

      if (params.includeFigures !== false) {
        const limit = Math.min(figurePaths.length, params.maxFigures ?? 1);
        for (let index = 0; index < limit; index += 1) {
          try {
            const file: TaskResultFigureFile = await client.getTaskResultFigure(params.taskId, {
              index,
              preferJson: false,
            });
            const bytes = Buffer.from(file.data);
            const mediaType = file.mediaType || mediaTypeForPath(file.path ?? figurePaths[index] ?? "");
            if (isVisionImageType(mediaType)) {
              const base64 = bytes.toString("base64");
              figures.push({
                path: file.path ?? figurePaths[index],
                url: `data:${mediaType};base64,${base64}`,
                mimeType: mediaType,
                role: "plot",
              });
              images.push({ type: "image", data: base64, mimeType: mediaType });
              imageIndices.push(index);
            }
          } catch (error) {
            notes.push(`Figure image #${index + 1} embedding failed: ${errorText(error)}`);
          }
        }
      }

      const qid = task.qid || undefined;
      const couplingId = qid?.includes("-") ? qid : undefined;
      const taskName = task.task_name || undefined;
      const runParameters = recordedParameters(task.run_parameters);
      const evidence: CalibrationEvidence = {
        id: params.taskId,
        source: "external",
        target: {
          kind: couplingId ? "coupling" : qid ? "qubit" : "system",
          id: qid,
          couplingId,
          qids: qid && !couplingId ? [qid] : undefined,
          chipId: task.chip_id || undefined,
        },
        task: {
          name: taskName,
          objective: `Evaluate QDash calibration task ${taskName ?? params.taskId}`,
          backend: task.chip_id || undefined,
          startedAt: task.start_at || undefined,
          completedAt: task.end_at || undefined,
          status: task.status || undefined,
          message: task.message?.trim() || undefined,
        },
        metrics: parameterValueRecord(task.output_parameters),
        parameters: { ...parameterValueRecord(task.input_parameters), ...parameterValueRecord(task.run_parameters) },
        runParameters,
        sweeps: sweepsOf(runParameters),
        inputParameters: recordedParameters(task.input_parameters),
        metricRecords: recordedParameters(task.output_parameters),
        figures: figures.length ? figures : undefined,
        notes:
          [
            task.message !== undefined ? `Task message: ${task.message}` : undefined,
            notes.length ? notes.join("\n") : undefined,
          ]
            .filter(Boolean)
            .join("\n\n") || undefined,
        resultJson: params.includeRawTaskResult
          ? task
          : {
              task_id: task.task_id,
              execution_id: task.execution_id,
              flow_name: task.flow_name,
              figure_path: figurePaths,
              json_figure_path: jsonFigurePaths,
            },
      };

      const result = toTextToolResult(
        qcalEvidenceText(evidence, { inputs: params.includeInputs === true, metrics: params.includeMetrics === true }),
        { evidence },
        {
          tool: "qdash_build_qcal_evidence",
          taskId: params.taskId,
          ...(evidence.task?.name ? { taskName: evidence.task.name } : {}),
          figureIndices: imageIndices,
          evidence,
        },
      );
      return { ...result, content: [...result.content, ...images] };
    },
  });
}
