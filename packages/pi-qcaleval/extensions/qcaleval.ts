/**
 * pi-qcaleval: evaluate calibration plots with a dedicated calibration VLM.
 *
 * The extension has no QDash dependency. It takes a plot (plus the experiment
 * background and criteria the host supplies for the task, and the context the
 * planner already knows) and asks the evaluation model the six QCalEval
 * questions, each as its own single-turn request the way the benchmark and
 * the Ising-Calibration training data lay them out. The planner decides what
 * to do with the diagnosis; whether a calibration loop continues is the
 * host's policy, not this tool's.
 */

import type { Api, ImageContent, Model } from "@earendil-works/pi-ai";
import type {
  AgentToolResult,
  ExtensionAPI,
  ExtensionToolContext,
} from "@earendil-works/pi-coding-agent";
import { Type, type Static } from "typebox";

import {
  askQuestions,
  FIT_ASSESSMENTS,
  OUTCOMES,
  QUESTIONS,
  type CallRecord,
  type Question,
} from "./answers.js";

export * from "./answers.js";

/** Figures per evaluation; a 16k-token deployment holds a few plots comfortably. */
export const MAX_IMAGES = 4;

/** Labeled example plots shown before the query, and the figures they may hold in total. */
export const MAX_EXAMPLES = 6;
export const MAX_EXAMPLE_IMAGES = 6;

/** Model ids of models fine-tuned for calibration plots; preferred when configured. */
export const CALIBRATION_MODEL_PATTERN = /ising-calibration/i;

/** Output budget when the model declares none; one answer is a few hundred tokens. */
const DEFAULT_MAX_TOKENS = 2048;
const MAX_OUTPUT_TOKENS = 4096;

export interface ModelSpec {
  provider: string;
  modelId: string;
}

/** Parse an explicit `provider/modelId` override; the model id may contain slashes (nvidia/...). */
export function parseModelSpec(value: string | undefined): ModelSpec | undefined {
  const spec = (value ?? "").trim();
  if (!spec) return undefined;
  const slash = spec.indexOf("/");
  if (slash <= 0 || slash === spec.length - 1) {
    throw new Error(`QCALEVAL_MODEL must be provider/modelId, got "${spec}"`);
  }
  return { provider: spec.slice(0, slash), modelId: spec.slice(slash + 1) };
}

/** The slice of pi's model registry the resolution needs. */
export interface ModelLookup {
  find(provider: string, modelId: string): Model<Api> | undefined;
  getAvailable(): Model<Api>[];
}

export type EvaluationModel =
  | { model: Model<Api>; fallback: false }
  | { model: Model<Api>; fallback: true }
  | { model?: undefined; error: string };

/**
 * Pick the model that judges the plot, without any host-specific setting:
 *
 * 1. `QCALEVAL_MODEL` (`provider/modelId`), an explicit override for the pi CLI;
 * 2. a configured calibration VLM, recognised by its id (Ising-Calibration);
 * 3. the conversation's own model, when it accepts images.
 *
 * A host that declares the calibration model in its models.json gets it
 * everywhere; one that does not (no Ising deployment) still gets a diagnosis
 * from the vision model it already runs, marked as a fallback.
 */
export function resolveEvaluationModel(
  registry: ModelLookup,
  current: Model<Api> | undefined,
  override: string | undefined,
): EvaluationModel {
  const spec = parseModelSpec(override);
  if (spec) {
    const model = registry.find(spec.provider, spec.modelId);
    return model
      ? { model, fallback: false }
      : { error: `model ${spec.provider}/${spec.modelId} is not configured (QCALEVAL_MODEL)` };
  }
  const calibration = registry
    .getAvailable()
    .find((model) => CALIBRATION_MODEL_PATTERN.test(model.id));
  if (calibration) return { model: calibration, fallback: false };
  if (current?.input.includes("image")) return { model: current, fallback: true };
  return {
    error:
      "no evaluation model: declare a calibration VLM (Ising-Calibration) in models.json, or run with a vision model",
  };
}

/** Output budget for one answer, within what the model allows. */
export function outputBudget(model: Pick<Model<Api>, "maxTokens">): number {
  return model.maxTokens > 0 ? Math.min(model.maxTokens, MAX_OUTPUT_TOKENS) : DEFAULT_MAX_TOKENS;
}

/** What Q3 asks the model to explain when the host gives no task-specific points. */
export const DEFAULT_GUIDANCE = [
  "What the observed behavior indicates about the calibration",
  "Whether the measurement is valid for its purpose (sweep range, resolution, signal quality)",
  "What calibration step follows",
] as const;

/** Q6 statuses when the host gives none; a task's own criteria replace them. */
export const DEFAULT_STATUSES: Readonly<Record<string, string>> = {
  SUCCESS: "The plot shows the expected behavior described above and the result is usable",
  SUBOPTIMAL:
    "Usable data, but a parameter of this experiment (range, amplitude, resolution) needs adjustment",
  NO_SIGNAL: "Flat or random data with no usable signal",
  ANOMALOUS: "Behavior that calls for upstream recalibration or shows uncontrolled effects",
};
export const DEFAULT_RANGE_FORMAT = "(<min>, <max>) of the swept parameter";

/** Task-specific pieces of the question templates, supplied by the host. */
export interface Criteria {
  /** Q3 "Explain:" bullets. */
  guidance?: ReadonlyArray<string>;
  /** Q5 schema: parameter name to its type or description. */
  parameters?: Readonly<Record<string, string>>;
  /** Q6 decision criteria: status code to the criterion; SUCCESS first. */
  statuses?: Readonly<Record<string, string>>;
  /** Q6 suggested-range format, e.g. "(<min 1/alpha>, <max 1/alpha>)". */
  range_format?: string;
}

export interface Figure {
  data: string;
  mimeType: string;
}

/** One labeled example plot: its figure(s) and the answers an expert validated. */
export interface LabeledExample {
  images: ReadonlyArray<Figure>;
  /** What the example shows, e.g. "drag_failure_no_signal" or a short title. */
  scenario?: string;
  /** Q3 answer for the example. */
  analysis?: string;
  /** Q5 answer for the example: JSON text or an object. */
  parameters?: string | Readonly<Record<string, unknown>>;
  /** Q6 status code of the example. */
  status?: string;
  /** Q6 suggested range of the example; "N/A" or empty for a success. */
  suggested_range?: string;
}

export type UserContentBlock =
  | { type: "text"; text: string }
  | { type: "image"; data: string; mimeType: string };

export interface PromptInput {
  /** The experiment background: what is swept and what a successful result looks like. */
  background?: string;
  /** The host's context: task, target, anything the background cannot know. */
  context: string;
  /** A specific point to address in the analysis (Q3). */
  question?: string;
  criteria?: Criteria;
  /** The figures; the last one is the measured result to judge. */
  images: ReadonlyArray<Figure>;
  /**
   * What the figures ahead of the last one are: an expected result to compare
   * against (default), or other views of the same task result, such as the raw
   * data without the fit overlays of the plot to judge.
   */
  companions?: "expected" | "same-result";
  examples?: ReadonlyArray<LabeledExample>;
}

/** The marker the templates use for the figure to judge, as the benchmark's prompts do. */
const IMAGE = "<image>";

function paragraphs(...parts: Array<string | undefined>): string {
  return parts.filter((part): part is string => Boolean(part && part.trim())).join("\n\n");
}

function opening(input: PromptInput, withBackground = true): string {
  const context = input.context.trim();
  return paragraphs(
    withBackground ? input.background?.trim() : undefined,
    context ? `Experiment context: ${context}` : undefined,
  );
}

/** Keep examples in order within the example and figure budgets; later ones are dropped. */
export function fitExamples(examples: ReadonlyArray<LabeledExample>): LabeledExample[] {
  const kept: LabeledExample[] = [];
  let figures = 0;
  for (const example of examples) {
    if (kept.length >= MAX_EXAMPLES) break;
    const labeled = Boolean(
      example.analysis?.trim() || example.status?.trim() || example.parameters,
    );
    if (!labeled || !example.images?.length) continue;
    if (figures + example.images.length > MAX_EXAMPLE_IMAGES) break;
    figures += example.images.length;
    kept.push(example);
  }
  return kept;
}

function parametersText(value: LabeledExample["parameters"]): string | undefined {
  if (value === undefined || value === null) return undefined;
  if (typeof value === "string") return value.trim() || undefined;
  return JSON.stringify(value);
}

function statusList(statuses: Readonly<Record<string, string>>): string {
  return Object.entries(statuses)
    .map(([code, criterion]) => `- ${code}: ${criterion}`)
    .join("\n");
}

/**
 * The text of one question's prompt, with `<image>` where each figure goes:
 * the example figures in order, then the figure to judge. Templates follow the
 * QCalEval dataset's prompts; the host's criteria fill the family-specific parts.
 */
export function questionTemplate(
  question: Question,
  input: PromptInput,
): { text: string; images: Figure[] } {
  const criteria = input.criteria ?? {};
  const examples = fitExamples(input.examples ?? []);
  const exampleImages: Figure[] = [];
  const demo = (example: LabeledExample): string => {
    exampleImages.push(...example.images);
    return example.images.map(() => IMAGE).join(" ");
  };
  const specific = input.question?.trim();
  let text: string;

  switch (question) {
    case "technical_description": {
      text = [
        `Describe the figure ${IMAGE} in JSON format.`,
        "",
        "Required fields:",
        "{",
        '  "plot_type": "scatter" | "line" | "heatmap" | "histogram",',
        '  "x_axis": {"label": string, "scale": "linear" | "log", "range": [min, max]},',
        '  "y_axis": {"label": string, "scale": "linear" | "log", "range": [min, max]},',
        '  "main_features": string',
        "}",
      ].join("\n");
      break;
    }
    case "experimental_conclusion": {
      text = paragraphs(
        opening(input),
        `Based on what you observe in the data ${IMAGE}, classify the experimental outcome.`,
        ["Options:", ...OUTCOMES.map((o) => `- ${o.option}: ${o.meaning}`)].join("\n"),
        "Provide your answer as:\nClassification: <your choice>\nReason: <brief explanation>",
      );
      break;
    }
    case "experimental_significance": {
      const shown = examples.filter((example) => example.analysis?.trim());
      if (shown.length > 0) {
        text = paragraphs(
          opening(input),
          "Here are example analyses for each scenario type in this experiment family:",
          ...shown.map(
            (example, index) =>
              `${demo(example)} Scenario "${example.scenario?.trim() || `example ${index + 1}`}":\n${example.analysis!.trim()}`,
          ),
          specific ? `Also address: ${specific}` : undefined,
          `Now analyze this chart:\n\n${IMAGE}`,
        );
      } else {
        const guidance = criteria.guidance?.filter((line) => line.trim()).length
          ? criteria.guidance.filter((line) => line.trim())
          : DEFAULT_GUIDANCE;
        text = paragraphs(
          opening(input),
          `What does this result ${IMAGE} imply?`,
          [
            "Explain:",
            ...guidance.map((line) => `- ${line.trim()}`),
            ...(specific ? [`- ${specific}`] : []),
          ].join("\n"),
          "Provide your assessment.",
        );
      }
      break;
    }
    case "fit_reliability": {
      text = paragraphs(
        opening(input),
        `Assess whether the fit to the data in this plot ${IMAGE} is reliable for parameter extraction.`,
        ["Options:", ...FIT_ASSESSMENTS.map((f) => `- ${f.option}`)].join("\n"),
        "Provide your answer as:\nAssessment: <your choice>\nReason: <brief explanation>",
      );
      break;
    }
    case "parameter_extraction": {
      const shown = examples.find((example) => parametersText(example.parameters));
      const schema = Object.entries(criteria.parameters ?? {});
      if (shown) {
        text = paragraphs(
          opening(input),
          "Here is an example of parameter extraction from a similar chart:",
          `${demo(shown)} Extracted parameters: ${parametersText(shown.parameters)}`,
          `Now extract parameters from this chart:\n\n${IMAGE}`,
        );
      } else if (schema.length > 0) {
        text = paragraphs(
          opening(input),
          `Extract the following parameters from this plot ${IMAGE}.`,
          `Report in JSON format:\n{${schema.map(([name, type]) => `"${name}": ${type}`).join(", ")}}\nUse "Unreliable" for a value the plot does not determine.`,
        );
      } else {
        text = paragraphs(
          opening(input),
          `Extract the physical parameters this plot ${IMAGE} determines.`,
          'Report in JSON format, one key per parameter with its value and unit, e.g. {"<parameter>": <value>, "<parameter>_unit": "<unit>"}. Use "Unreliable" for a value the plot does not determine.',
        );
      }
      break;
    }
    case "calibration_diagnosis": {
      const statuses =
        criteria.statuses && Object.keys(criteria.statuses).length > 0
          ? criteria.statuses
          : DEFAULT_STATUSES;
      const range = criteria.range_format?.trim() || DEFAULT_RANGE_FORMAT;
      const shown = examples.filter((example) => example.status?.trim());
      if (shown.length > 0) {
        text = paragraphs(
          opening(input),
          `Classify this chart given the following labeled examples.\n\nDECISION CRITERIA\n${statusList(statuses)}`,
          ...shown.map(
            (example) =>
              `${demo(example)} Status: ${example.status!.trim().toUpperCase()}\nSuggested range: ${example.suggested_range?.trim() || "N/A"}`,
          ),
          `Now classify this chart:\n\n${IMAGE}`,
        );
      } else {
        text = paragraphs(
          opening(input),
          `Evaluate the image ${IMAGE} and determine the experiment status.`,
          `DECISION CRITERIA\n${statusList(statuses)}`,
          `When the status is not SUCCESS, provide a SPECIFIC suggested ${range}.`,
          `The response MUST follow this exact format:\n\nStatus: <one of the listed statuses>\nSuggested range: ${range} (or "N/A" if SUCCESS)\nNotes: <1-3 sentences explaining your reasoning>`,
        );
      }
      break;
    }
  }

  // A reference figure ahead of the measured one (a task review opens with
  // the expected plot) is shown first, as the benchmark shows its examples.
  const query = input.images[input.images.length - 1];
  const references = input.images.slice(0, -1);
  if (references.length > 0) {
    const plural = references.length === 1 ? "" : "s";
    const heading =
      input.companions === "same-result"
        ? `Other figure${plural} of the same measurement, to read features the overlays of the last figure may hide; the last figure is the one to judge:`
        : `Reference figure${plural} for comparison (expected result); the last figure is the measured result to judge:`;
    text = paragraphs(`${heading}\n${references.map(() => IMAGE).join(" ")}`, text);
  }
  return { text, images: [...references, ...exampleImages, ...(query ? [query] : [])] };
}

/**
 * One question's user turn as content blocks: the template text with each
 * `<image>` replaced by the next figure, images as native blocks. `prompt` is
 * the same turn as text with `[figure]` where an image was, for the record.
 */
export function buildQuestionContent(
  question: Question,
  input: PromptInput,
): { content: UserContentBlock[]; prompt: string } {
  const { text, images } = questionTemplate(question, input);
  const content: UserContentBlock[] = [];
  const parts = text.split(IMAGE);
  parts.forEach((part, index) => {
    if (part.trim()) content.push({ type: "text", text: part.trim() });
    const figure = images[index];
    if (index < parts.length - 1 && figure)
      content.push({ type: "image", data: figure.data, mimeType: figure.mimeType });
  });
  const prompt = text
    .replace(/<image>/g, "[figure]")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
  return { content, prompt };
}

/** The prompts of several questions as one text, headed by the question key, for the record. */
export function promptRecord(
  prompts: ReadonlyArray<{ question: Question; prompt: string }>,
): string {
  return prompts.map(({ question, prompt }) => `## ${question}\n${prompt}`).join("\n\n");
}

// ---------------------------------------------------------------------------
// The tool
// ---------------------------------------------------------------------------

const imageSchema = Type.Object({
  data: Type.String({ description: "Base64 image bytes (no data: prefix)" }),
  mimeType: Type.String({ description: "image/png or image/jpeg" }),
});

const exampleSchema = Type.Object({
  images: Type.Array(imageSchema, { minItems: 1 }),
  scenario: Type.Optional(Type.String({ description: "What the example shows, in a few words" })),
  analysis: Type.Optional(
    Type.String({
      description: "The expert's analysis of the example (its experimental_significance answer)",
    }),
  ),
  parameters: Type.Optional(
    Type.Union([Type.String(), Type.Record(Type.String(), Type.Unknown())], {
      description: "The parameters read from the example plot, as JSON",
    }),
  ),
  status: Type.Optional(
    Type.String({ description: "The example's status code (its calibration_diagnosis answer)" }),
  ),
  suggested_range: Type.Optional(
    Type.String({ description: "The example's suggested range, or N/A" }),
  ),
});

const criteriaSchema = Type.Object({
  guidance: Type.Optional(
    Type.Array(Type.String(), { description: "Points the analysis should explain" }),
  ),
  parameters: Type.Optional(
    Type.Record(Type.String(), Type.String(), {
      description: "Parameters to extract: name to type, e.g. float",
    }),
  ),
  statuses: Type.Optional(
    Type.Record(Type.String(), Type.String(), {
      description: "Decision criteria: status code to criterion, SUCCESS first",
    }),
  ),
  range_format: Type.Optional(
    Type.String({ description: "Format of the suggested range for a failed status" }),
  ),
});

const questionSchema = Type.Union(QUESTIONS.map((question) => Type.Literal(question)));

const parameters = Type.Object({
  context: Type.String({
    description:
      "Experiment context the background cannot know: task name, target qubit/coupling, swept range, previous values",
  }),
  question: Type.Optional(
    Type.String({
      description: "A specific point the analysis should address, on top of the standard questions",
    }),
  ),
  task_name: Type.Optional(
    Type.String({
      description:
        "The calibration task's name as the host knows it (e.g. CheckRabi). Lets the host supply the background and criteria for the experiment.",
    }),
  ),
  task_id: Type.Optional(
    Type.String({
      minLength: 1,
      pattern: "\\S",
      description:
        "The task result whose figure, already fetched in this conversation, should be judged. Lets the host supply that figure instead of the newest one of `task_name`; pass it instead of fetching the figure again.",
    }),
  ),
  figure_index: Type.Optional(
    Type.Integer({
      minimum: 0,
      description:
        "The index of the figure within the task result, as it was fetched (e.g. 0 for the first, often the marked plot). With `task_id`, targets one already-fetched figure when several of the task are in the conversation.",
    }),
  ),
  figure_indices: Type.Optional(
    Type.Array(Type.Integer({ minimum: 0 }), {
      minItems: 1,
      maxItems: MAX_IMAGES,
      uniqueItems: true,
      description:
        "Several already-fetched figures of the `task_id` result, judged together in this order; the last is the one to judge and the others are shown ahead of it. For a 2D spectroscopy task pass [1, 0]: the raw plot first, unobstructed, then the marked plot. Requires `task_id`; do not combine with `figure_index`.",
    }),
  ),
  knowledge: Type.Optional(
    Type.String({
      description:
        "Normally omitted: the host supplies the experiment background for `task_name` (what is swept, what a successful result looks like). Fill only to override it with text you were given.",
    }),
  ),
  criteria: Type.Optional(criteriaSchema),
  images: Type.Optional(
    Type.Array(imageSchema, {
      description:
        "Normally omitted: the host supplies the newest figures of the conversation. Fill only with real base64 image bytes you were given; never with placeholders or descriptions.",
    }),
  ),
  max_images: Type.Optional(
    Type.Integer({
      minimum: 1,
      maximum: MAX_IMAGES,
      description:
        "How many of the newest figures the host should supply when `images` is omitted (default 1). Use 2 when an expected reference figure precedes the measured one, and describe their order in `context`.",
    }),
  ),
  use_examples: Type.Optional(
    Type.Boolean({
      description:
        "Set true only when the user asked to judge against labeled reference examples: the host then supplies its expert-labeled example plots for `task_name` (in-context examples). Default false.",
    }),
  ),
  examples: Type.Optional(
    Type.Array(exampleSchema, {
      maxItems: MAX_EXAMPLES,
      description:
        "Normally omitted: the host supplies labeled examples when `use_examples` is true. Each is one or more real figures with the expert's answers.",
    }),
  ),
  questions: Type.Optional(
    Type.Array(questionSchema, {
      minItems: 1,
      description: "The questions to ask (default: all six, in order).",
    }),
  ),
  dry_run: Type.Optional(
    Type.Boolean({
      description:
        "Build the prompts and return them without asking the model, to show what it would be sent. The figure may be omitted.",
    }),
  ),
  model: Type.Optional(
    Type.String({
      description:
        "Normally omitted: the evaluation model as `provider/modelId`, when the host offers several. It must be configured; otherwise the configured calibration VLM judges.",
    }),
  ),
});

/** Stored on the tool result; the host reads `diagnosis` without reparsing text. */
export interface EvaluationDetails {
  /** The model that judged the plot; absent when none could be resolved. */
  model?: ModelSpec;
  /** True when no calibration VLM was configured and the conversation's model judged instead. */
  fallback?: boolean;
  /** The parsed answers by question, plus `success`. */
  diagnosis?: Record<string, unknown> | null;
  /** Every answered question's text, as returned. */
  answers?: Partial<Record<Question, string>>;
  /** The questions asked, in order. */
  questions?: Question[];
  /** Questions asked that got no answer. */
  missing_keys?: Question[];
  /** Model calls made, retries included. */
  attempts?: number;
  /** "length" when a call hit the output budget; otherwise how the calls ended. */
  stop_reason?: string;
  /** Every model call made, by question: duration, stop reason, output tokens. */
  calls?: CallRecord[];
  /** The user turns the model was sent, one per question, so the host can show what it saw. */
  prompt?: string;
  /** The same turns by question. */
  prompts?: Partial<Record<Question, string>>;
  /** How many labeled examples were shown. */
  examples_used?: number;
  /** True when the prompts were built but the model was not asked. */
  dry_run?: boolean;
}

function failure(spec: ModelSpec | undefined, text: string): AgentToolResult<EvaluationDetails> {
  return {
    content: [{ type: "text", text: `qcal_evaluate: ${text}` }],
    details: spec ? { model: spec } : {},
    isError: true,
  };
}

function isFigureIndex(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

/**
 * Why a `task_id`, `figure_index`, or `figure_indices` the caller set is
 * unusable; undefined when all are omitted or valid. A malformed target is
 * refused, never rounded or ignored, so it cannot select another figure.
 */
export function targetProblem(params: {
  task_id?: unknown;
  figure_index?: unknown;
  figure_indices?: unknown;
}): string | undefined {
  if (
    params.task_id !== undefined &&
    (typeof params.task_id !== "string" || !params.task_id.trim())
  ) {
    return "task_id must be a non-blank task result ID; omit it to judge the newest figure.";
  }
  const index = params.figure_index;
  if (index !== undefined && !isFigureIndex(index)) {
    return "figure_index must be a non-negative integer; omit it to judge the newest figure.";
  }
  const indices = params.figure_indices;
  if (indices === undefined) return undefined;
  if (index !== undefined) {
    return "figure_index and figure_indices are mutually exclusive; pass figure_indices alone to judge several figures.";
  }
  if (params.task_id === undefined) {
    return "figure_indices requires task_id: name the task result whose figures were fetched.";
  }
  if (
    !Array.isArray(indices) ||
    indices.length === 0 ||
    indices.length > MAX_IMAGES ||
    !indices.every(isFigureIndex) ||
    new Set(indices).size !== indices.length
  ) {
    return `figure_indices must be a list of 1 to ${MAX_IMAGES} distinct non-negative integers, e.g. [1, 0].`;
  }
  return undefined;
}

/**
 * The tool's `prepareArguments`: refuse a malformed target before the host
 * validates the call. pi's validator coerces arguments (`0.5` and `"0"` to
 * `0`, `5` to `"5"`, `null` to omitted), which would turn a malformed target
 * into a valid one naming another figure; a throw here makes the call invalid.
 */
export function prepareEvaluateArguments(args: unknown): Static<typeof parameters> {
  if (args && typeof args === "object" && !Array.isArray(args)) {
    const problem = targetProblem(
      args as { task_id?: unknown; figure_index?: unknown; figure_indices?: unknown },
    );
    if (problem) throw new Error(`qcal_evaluate: ${problem}`);
  }
  return args as Static<typeof parameters>;
}

/** Why no plot reached the evaluation; names the figure the caller targeted, if any. */
export function missingPlotText(params: {
  task_id?: string;
  figure_index?: number;
  figure_indices?: ReadonlyArray<number>;
}): string {
  if (params.figure_indices !== undefined) {
    const list = params.figure_indices.join(", ");
    return `not every figure of task_id ${params.task_id} with figure_indices [${list}] is in the conversation, and a partial set is never judged. Fetch each of figure index(es) ${list} of that task result (qdash_get_task_figures with that index, or qdash_build_qcal_evidence with enough maxFigures), then call again.`;
  }
  const target = [
    params.task_id ? `task_id ${params.task_id}` : undefined,
    params.figure_index !== undefined ? `figure_index ${params.figure_index}` : undefined,
  ].filter(Boolean);
  if (target.length === 0)
    return "no plot was given. Pass the figure in `images` or fetch it first.";
  return `no figure matching ${target.join(", ")} is in the conversation. Check the task_id and figure_index of a figure already fetched, or fetch that figure first.`;
}

export default function qcalevalExtension(pi: ExtensionAPI) {
  pi.registerTool<typeof parameters, EvaluationDetails>({
    name: "qcal_evaluate",
    label: "Evaluate Calibration Plot",
    description:
      "Send a calibration experiment plot to the calibration-evaluation VLM and return its diagnosis: technical description, outcome classification, significance, fit reliability, extracted parameters, and calibration status.",
    promptSnippet: "Diagnose a calibration plot with the dedicated calibration VLM",
    promptGuidelines: [
      "Use qcal_evaluate for every calibration figure you need to judge, instead of judging it yourself.",
      "Pass the task name and target as context so the diagnosis is specific; do not pass fitted values, the model reads the plot.",
      "Pass task_name when you know it: the host then supplies the background and criteria for that task.",
      "To judge a figure already fetched in the conversation, pass its task_id (and figure_index, e.g. 0) instead of fetching it again.",
      "For a 2D spectroscopy task (CheckResonatorSpectroscopy, CheckQubitSpectroscopy), fetch both figures and pass task_id with figure_indices: [1, 0], so the raw plot comes first and the marked plot last.",
      "Set use_examples true only when the user asked for a judgement against labeled reference examples.",
      "Treat the returned diagnosis as the evaluation of record; add your own reasoning only on top of it.",
    ],
    parameters,
    prepareArguments: prepareEvaluateArguments,
    async execute(
      _toolCallId: string,
      params: Static<typeof parameters>,
      signal: AbortSignal | undefined,
      _onUpdate: unknown,
      ctx: ExtensionToolContext,
    ): Promise<AgentToolResult<EvaluationDetails>> {
      let resolved: EvaluationModel;
      try {
        resolved = resolveEvaluationModel(
          ctx.modelRegistry,
          ctx.model,
          params.model?.trim() || process.env.QCALEVAL_MODEL,
        );
      } catch (error) {
        return failure(undefined, error instanceof Error ? error.message : String(error));
      }
      const malformed = targetProblem(params);
      if (malformed) return failure(undefined, malformed);
      const dryRun = params.dry_run === true;
      if (!resolved.model && !dryRun) return failure(undefined, resolved.error);
      const spec: ModelSpec | undefined = resolved.model
        ? { provider: resolved.model.provider, modelId: resolved.model.id }
        : undefined;
      const images: ImageContent[] = (params.images ?? []).map((image) => ({
        type: "image",
        data: image.data,
        mimeType: image.mimeType,
      }));
      if (images.length === 0) {
        if (!dryRun) return failure(spec, missingPlotText(params));
        // The prompts are the same whatever the figure; a placeholder stands in.
        images.push({ type: "image", data: "", mimeType: "image/png" });
      }

      const requested = new Set<string>(params.questions ?? []);
      const questions: Question[] =
        requested.size > 0
          ? QUESTIONS.filter((question) => requested.has(question))
          : [...QUESTIONS];
      const input: PromptInput = {
        background: params.knowledge,
        context: params.context,
        question: params.question,
        criteria: params.criteria,
        images: images.map((image) => ({ data: image.data, mimeType: image.mimeType })),
        ...(params.figure_indices !== undefined ? { companions: "same-result" as const } : {}),
        examples: params.examples ?? [],
      };
      const turns = new Map(
        questions.map((question) => [question, buildQuestionContent(question, input)]),
      );
      const examplesUsed = fitExamples(input.examples ?? []).length;
      const prompts = Object.fromEntries(
        questions.map((question) => [question, turns.get(question)!.prompt]),
      ) as Partial<Record<Question, string>>;
      const prompt = promptRecord(
        questions.map((question) => ({ question, prompt: turns.get(question)!.prompt })),
      );
      if (dryRun || !resolved.model) {
        return {
          content: [{ type: "text", text: prompt }],
          details: {
            ...(spec ? { model: spec } : {}),
            ...(resolved.model && resolved.fallback ? { fallback: true } : {}),
            dry_run: true,
            questions,
            prompt,
            prompts,
            ...(examplesUsed ? { examples_used: examplesUsed } : {}),
          },
        };
      }
      const { model, fallback } = resolved;
      const answers = await askQuestions(questions, (question) =>
        ctx.modelRegistry.complete(
          model,
          {
            messages: [
              {
                role: "user",
                content: turns
                  .get(question)!
                  .content.map((block) =>
                    block.type === "text"
                      ? { type: "text" as const, text: block.text }
                      : { type: "image" as const, data: block.data, mimeType: block.mimeType },
                  ),
                timestamp: Date.now(),
              },
            ],
          },
          { signal, maxTokens: outputBudget(model) },
        ),
      );
      // Usage rides on the tool result, failed or not: Pi counts toolResult usage in the footer and
      // session stats, and agent-runtime reads it from the result. pi.appendUsage() would count it twice.
      const usage = answers.usage ? { usage: answers.usage } : {};
      if (answers.missing.length === questions.length) {
        const error = Object.values(answers.errors)[0];
        return { ...failure(spec, error ?? "the model answered none of the questions"), ...usage };
      }
      return {
        content: [{ type: "text", text: JSON.stringify(answers.diagnosis, null, 2) }],
        details: {
          model: spec,
          ...(fallback ? { fallback: true } : {}),
          diagnosis: answers.diagnosis,
          answers: answers.answers,
          questions: answers.questions,
          ...(answers.missing.length > 0 ? { missing_keys: answers.missing } : {}),
          attempts: answers.attempts,
          stop_reason: answers.stopReason,
          calls: answers.calls,
          prompt,
          prompts,
          ...(examplesUsed ? { examples_used: examplesUsed } : {}),
        },
        ...usage,
      };
    },
  });
}
