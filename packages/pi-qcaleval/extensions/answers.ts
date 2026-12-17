/**
 * The six QCalEval questions and their answers: the question vocabulary, the
 * parsing of each answer into the diagnosis, and the per-question model calls.
 * qcaleval.ts builds the prompts and registers the tool; it re-exports these.
 */

import type { AssistantMessage, Usage } from "@earendil-works/pi-ai";

// ---------------------------------------------------------------------------
// The six questions
// ---------------------------------------------------------------------------

/**
 * The QCalEval questions, keyed as the benchmark keys its responses, in the
 * order the paper numbers them (Q1–Q6). Each is asked in its own request.
 */
export const QUESTIONS = [
  "technical_description",
  "experimental_conclusion",
  "experimental_significance",
  "fit_reliability",
  "parameter_extraction",
  "calibration_diagnosis",
] as const;
export type Question = (typeof QUESTIONS)[number];

/** Questions that take labeled demonstrations (the benchmark's ICL mode). */
export const ICL_QUESTIONS: ReadonlySet<Question> = new Set<Question>([
  "experimental_significance",
  "parameter_extraction",
  "calibration_diagnosis",
]);

/** The four outcomes of Q2, as the benchmark words them, with the key the diagnosis uses. */
export const OUTCOMES = [
  {
    key: "expected",
    option: "Expected behavior",
    meaning: "Experiment produced usable calibration data",
  },
  {
    key: "suboptimal",
    option: "Suboptimal parameters",
    meaning: "Working but needs parameter adjustment within this experiment",
  },
  {
    key: "anomalous",
    option: "Anomalous behavior",
    meaning: "Requires upstream recalibration or shows uncontrollable quantum effects",
  },
  {
    key: "apparatus",
    option: "Apparatus issue",
    meaning: "No meaningful signal — measurement system misconfigured",
  },
] as const;
export type Outcome = (typeof OUTCOMES)[number]["key"];

/** The three answers of Q4, with the key the diagnosis uses. */
export const FIT_ASSESSMENTS = [
  { key: "reliable", option: "Reliable" },
  { key: "unreliable", option: "Unreliable" },
  { key: "no_fit", option: "No fit" },
] as const;
export type FitAssessment = (typeof FIT_ASSESSMENTS)[number]["key"];

// ---------------------------------------------------------------------------
// Answers
// ---------------------------------------------------------------------------

/** Pull the text blocks of the assistant answer, dropping thinking. */
export function answerText(message: AssistantMessage): string {
  return message.content
    .map((block) => (block.type === "text" ? block.text : ""))
    .join("")
    .trim();
}

/**
 * Parse the first JSON object in an answer, tolerating a code fence, a
 * "thought" preamble or trailing commentary around it: the first balanced
 * `{...}` is taken.
 */
export function parseJsonObject(text: string): Record<string, unknown> | undefined {
  const start = text.indexOf("{");
  if (start < 0) return undefined;
  let depth = 0;
  let inString = false;
  for (let i = start; i < text.length; i++) {
    const ch = text[i];
    if (inString) {
      if (ch === "\\") i++;
      else if (ch === '"') inString = false;
      continue;
    }
    if (ch === '"') inString = true;
    else if (ch === "{") depth++;
    else if (ch === "}" && --depth === 0) {
      return parseObject(text.slice(start, i + 1));
    }
  }
  return undefined;
}

/**
 * Parse one JSON object. The model writes LaTeX such as `\pi` inside strings,
 * which is an invalid JSON escape, so a failed strict parse is retried with
 * every backslash that does not start a JSON escape doubled.
 */
function parseObject(json: string): Record<string, unknown> | undefined {
  for (const candidate of [json, json.replace(/\\(?!["\\/bfnrtu])/g, "\\\\")]) {
    try {
      const parsed: unknown = JSON.parse(candidate);
      if (typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)) {
        return parsed as Record<string, unknown>;
      }
      return undefined;
    } catch {
      // Try the lenient candidate next.
    }
  }
  return undefined;
}

/** The value after `Label:` on its own line (markdown emphasis tolerated), or undefined. */
export function labeledLine(text: string, label: string): string | undefined {
  const match = text.match(
    new RegExp(`^[ \\t]*[*_#]*${label}[*_]*[ \\t]*:[*_ \\t]*(.+?)[ \\t]*$`, "im"),
  );
  return match?.[1]?.replace(/[*_]+$/, "").trim() || undefined;
}

/** Everything after `Label:` to the end of the text, across lines. */
function labeledRest(text: string, label: string): string | undefined {
  const match = text.match(
    new RegExp(`^[ \\t]*[*_#]*${label}[*_]*[ \\t]*:[*_ \\t]*([\\s\\S]*)$`, "im"),
  );
  return match?.[1]?.trim() || undefined;
}

export function parseOutcome(text: string): Outcome | null {
  const line = (labeledLine(text, "Classification") ?? text).toLowerCase();
  for (const outcome of OUTCOMES) {
    if (line.includes(outcome.key) || line.includes(outcome.option.toLowerCase()))
      return outcome.key;
  }
  return null;
}

export function parseFitAssessment(text: string): FitAssessment | null {
  const line = (labeledLine(text, "Assessment") ?? text).toLowerCase();
  if (/\bno fit\b|\bno_fit\b/.test(line)) return "no_fit";
  if (/\bunreliable\b/.test(line)) return "unreliable";
  if (/\breliable\b/.test(line)) return "reliable";
  return null;
}

/** A status code as the benchmark normalises it: trimmed, upper-cased, spaces as underscores. */
export function normalizeStatus(value: string | undefined): string | null {
  const code = (value ?? "")
    .replace(/[`*]+/g, "")
    .trim()
    .split(/\s*\(|\s+[—–-]\s+/)[0]
    ?.trim()
    .toUpperCase()
    .replace(/[\s-]+/g, "_");
  return code && /^[A-Z][A-Z0-9_]*$/.test(code) ? code : null;
}

/** The parsed value of one answer, in the shape the diagnosis stores for that question. */
export function parseAnswer(question: Question, text: string): unknown {
  switch (question) {
    case "technical_description":
      return parseJsonObject(text) ?? text;
    case "experimental_conclusion":
      return { classification: parseOutcome(text), reason: labeledRest(text, "Reason") ?? "" };
    case "experimental_significance":
      return text;
    case "fit_reliability":
      return { assessment: parseFitAssessment(text), reason: labeledRest(text, "Reason") ?? "" };
    case "parameter_extraction": {
      const object = parseJsonObject(text);
      if (object) return object;
      return text.trim().toLowerCase() === "null" ? null : text;
    }
    case "calibration_diagnosis": {
      const range = labeledLine(text, "Suggested range");
      return {
        status: normalizeStatus(labeledLine(text, "Status")),
        suggested_range: range && !/^n\/?a$/i.test(range) ? range : null,
        notes: labeledRest(text, "Notes") ?? "",
      };
    }
  }
}

/**
 * The diagnosis from the parsed answers, plus `success`: the Q6 status is
 * SUCCESS; without a Q6 answer, the Q2 outcome is expected; null when neither
 * was answered.
 */
export function assembleDiagnosis(
  answers: Partial<Record<Question, unknown>>,
): Record<string, unknown> {
  const diagnosis: Record<string, unknown> = {};
  for (const question of QUESTIONS) {
    if (question in answers) diagnosis[question] = answers[question];
  }
  const status = (answers.calibration_diagnosis as { status?: unknown } | undefined)?.status;
  const outcome = (answers.experimental_conclusion as { classification?: unknown } | undefined)
    ?.classification;
  diagnosis.success =
    typeof status === "string"
      ? status === "SUCCESS"
      : answers.calibration_diagnosis === undefined && typeof outcome === "string"
        ? outcome === "expected"
        : null;
  return diagnosis;
}

/** One model call made for an answer, for the record: how long it took and how it ended. */
export interface CallRecord {
  question: Question;
  duration_ms: number;
  stop_reason: string;
  /** Prompt tokens the model counted for the call, images included. */
  input_tokens?: number;
  output_tokens?: number;
}

/** The answers of one evaluation, read for the record. */
export interface Answers {
  diagnosis: Record<string, unknown>;
  /** Every answered question's text, as returned. */
  answers: Partial<Record<Question, string>>;
  questions: Question[];
  /** Questions asked that got no answer (a model error, or an empty reply). */
  missing: Question[];
  /** Model calls made, retries included. */
  attempts: number;
  stopReason: string;
  usage?: Usage;
  calls: CallRecord[];
  /** The error of the last failed call, when every call for some question failed. */
  errors: Partial<Record<Question, string>>;
}

/** Token usage of two calls together, so a retried answer is billed as both. */
export function addUsage(a: Usage | undefined, b: Usage | undefined): Usage | undefined {
  if (!a || !b) return a ?? b;
  const sum = (x: number | undefined, y: number | undefined) => (x ?? 0) + (y ?? 0);
  return {
    ...a,
    input: sum(a.input, b.input),
    output: sum(a.output, b.output),
    cacheRead: sum(a.cacheRead, b.cacheRead),
    cacheWrite: sum(a.cacheWrite, b.cacheWrite),
    ...(a.cacheWrite1h === undefined && b.cacheWrite1h === undefined
      ? {}
      : { cacheWrite1h: sum(a.cacheWrite1h, b.cacheWrite1h) }),
    ...(a.reasoning === undefined && b.reasoning === undefined
      ? {}
      : { reasoning: sum(a.reasoning, b.reasoning) }),
    ...(a.imageOutput === undefined && b.imageOutput === undefined
      ? {}
      : { imageOutput: sum(a.imageOutput, b.imageOutput) }),
    totalTokens: sum(a.totalTokens, b.totalTokens),
    cost: {
      input: sum(a.cost?.input, b.cost?.input),
      output: sum(a.cost?.output, b.cost?.output),
      cacheRead: sum(a.cost?.cacheRead, b.cost?.cacheRead),
      cacheWrite: sum(a.cost?.cacheWrite, b.cost?.cacheWrite),
      total: sum(a.cost?.total, b.cost?.total),
    },
  };
}

/**
 * Ask every question, each in its own request, all at once. A call that
 * fails (a transport or server error) is retried once, as the benchmark
 * retries API failures; an answer is never re-asked for its content. Each
 * call's duration and stop reason are kept, so a slow evaluation can be
 * traced to the question that ran long.
 */
export async function askQuestions(
  questions: ReadonlyArray<Question>,
  call: (question: Question) => Promise<AssistantMessage>,
  clock: () => number = Date.now,
): Promise<Answers> {
  const calls: CallRecord[] = [];
  const usages: Usage[] = [];
  const ask = async (question: Question): Promise<AssistantMessage> => {
    const started = clock();
    const message = await call(question);
    calls.push({
      question,
      duration_ms: Math.max(0, clock() - started),
      stop_reason: message.stopReason,
      ...(message.usage
        ? { input_tokens: message.usage.input, output_tokens: message.usage.output }
        : {}),
    });
    if (message.usage) usages.push(message.usage);
    return message;
  };
  const results = await Promise.all(
    questions.map(async (question) => {
      let message = await ask(question);
      if (message.stopReason === "error") message = await ask(question);
      return { question, message };
    }),
  );
  const answers: Partial<Record<Question, string>> = {};
  const parsed: Partial<Record<Question, unknown>> = {};
  const errors: Partial<Record<Question, string>> = {};
  const missing: Question[] = [];
  for (const { question, message } of results) {
    const text = message.stopReason === "error" ? "" : answerText(message);
    if (!text) {
      missing.push(question);
      if (message.stopReason === "error") errors[question] = message.errorMessage ?? "model error";
      continue;
    }
    answers[question] = text;
    parsed[question] = parseAnswer(question, text);
  }
  // Calls finish in any order; the record lists them by question.
  calls.sort((a, b) => QUESTIONS.indexOf(a.question) - QUESTIONS.indexOf(b.question));
  const stops = calls.map((c) => c.stop_reason);
  const stopReason = stops.includes("length")
    ? "length"
    : missing.length === questions.length && stops.length
      ? stops[stops.length - 1]!
      : "stop";
  return {
    diagnosis: assembleDiagnosis(parsed),
    answers,
    questions: [...questions],
    missing,
    attempts: calls.length,
    stopReason,
    usage: usages.reduce<Usage | undefined>((sum, usage) => addUsage(sum, usage), undefined),
    calls,
    errors,
  };
}
