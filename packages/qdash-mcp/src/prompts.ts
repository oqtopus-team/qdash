/**
 * MCP prompts: short, read-only diagnostic workflows a client can offer its user (`prompts/list`)
 * and expand into a first message (`prompts/get`). Each names only tools this server offers and
 * skill resources it serves; tests hold every prompt to that, so a prompt never points the model
 * at a write or a refused tool.
 */
import {
  ErrorCode,
  McpError,
  type GetPromptResult,
  type Prompt,
} from "@modelcontextprotocol/sdk/types.js";

type PromptArguments = Readonly<Record<string, string | undefined>>;

interface QDashPrompt {
  readonly prompt: Prompt;
  /** The first user message for `args`, whose required arguments are present. */
  text(args: PromptArguments): string;
}

// Arguments are identifiers such as a chip, an execution, or a qubit: one short line.
const MAX_ARGUMENT_LENGTH = 200;
const hasControlCharacter = (value: string) =>
  [...value].some((character) => {
    const code = character.charCodeAt(0);
    return code < 0x20 || code === 0x7f;
  });

const READ_ONLY_NOTE =
  "Every QDash tool here only reads. Do not claim to have run, saved, committed, or applied anything; when a write would be the next step, say so and leave it to the user in QDash.";

const chip = (args: PromptArguments) =>
  args.chipId
    ? `chip \`${args.chipId}\``
    : "the default chip (resolve it with `qdash_get_default_chip`)";

const PROMPTS: readonly QDashPrompt[] = [
  {
    prompt: {
      name: "chip-health",
      title: "Chip health check",
      description:
        "Summarize a chip's current calibration state, recent activity, and what to look at next.",
      arguments: [{ name: "chipId", description: "Chip ID; the default chip when omitted." }],
    },
    text: (args) =>
      [
        `Assess the health of ${chip(args)} in QDash.`,
        "1. Call `qdash_current_time` so that recent and stale are judged against now.",
        "2. Read the stored state with `qdash_get_chip_metrics` and `qdash_recent_calibration_summary`.",
        "3. Find degraded or drifting targets with `qdash_triage_overview` and `qdash_degradation_report`.",
        "Report the overall state, the targets that need attention and the evidence for each, and the next read-only checks. Follow qdash://skills/qdash for tool choice.",
        READ_ONLY_NOTE,
      ].join("\n"),
  },
  {
    prompt: {
      name: "triage-execution",
      title: "Triage an execution",
      description:
        "Diagnose the failed or warned tasks of a calibration execution from QDash's records.",
      arguments: [
        {
          name: "executionId",
          description: "Execution ID; the latest failed execution when omitted.",
        },
        { name: "chipId", description: "Chip ID used to find the latest execution." },
      ],
    },
    text: (args) =>
      [
        args.executionId
          ? `Triage QDash execution \`${args.executionId}\`.`
          : `Find the latest failed execution of ${chip(args)} with \`qdash_list_executions\` and triage it.`,
        "1. Read it with `qdash_get_execution`, then build the triage context with `qdash_build_execution_triage_context`.",
        "2. For each flagged task, read `qdash_get_task_result_evidence` and the task's expectations with `qdash_get_task_knowledge`; inspect its plots with `qdash_get_task_figures`.",
        "3. Follow the provenance lineage the triage context lists; do not mix in unrelated executions.",
        "Report each failed or warned task with its likely cause, the evidence, and what remains unknown. Report missing context as missing.",
        READ_ONLY_NOTE,
      ].join("\n"),
  },
  {
    prompt: {
      name: "investigate-target",
      title: "Investigate a qubit or coupling",
      description: "Explain the recent behavior and drift of one qubit or coupling.",
      arguments: [
        {
          name: "target",
          description: "Qubit or coupling ID, such as 12 or 12-13.",
          required: true,
        },
        { name: "chipId", description: "Chip ID; the default chip when omitted." },
      ],
    },
    text: (args) =>
      [
        `Investigate target \`${args.target ?? ""}\` on ${chip(args)}.`,
        "1. Start with `qdash_target_report`, then `qdash_investigate` for recent calibrations of it.",
        "2. Look at the drift of its key metrics with `qdash_get_timeseries`, and what changed with `qdash_compare_calibration`.",
        "3. For time-series reasoning, follow qdash://skills/qdash-timeseries-diagnosis.",
        "Report what changed, when, the likely cause with its evidence, and the read-only checks that would confirm it.",
        READ_ONLY_NOTE,
      ].join("\n"),
  },
  {
    prompt: {
      name: "calibration-guide",
      title: "Plan a calibration",
      description:
        "Recommend the next calibration steps for a chip or target, without running them.",
      arguments: [
        { name: "chipId", description: "Chip ID; the default chip when omitted." },
        {
          name: "target",
          description: "Qubit or coupling to focus on; the whole chip when omitted.",
        },
        { name: "goal", description: "What the calibration should achieve, in your words." },
      ],
    },
    text: (args) =>
      [
        `Plan calibration of ${args.target ? `target \`${args.target}\` on ` : ""}${chip(args)}${args.goal ? ` with this goal: ${args.goal}` : ""}.`,
        "1. Read qdash://skills/qdash, then qdash://skills/qdash-one-qubit-calibration or qdash://skills/qdash-two-qubit-calibration as the target needs.",
        "2. Check the current state with `qdash_get_chip_metrics` and `qdash_recommend_next_action`, then draft the plan with `qdash_plan_calibration`.",
        "3. To propose a calibration run, look up its tasks with `qdash_get_calibration_catalog` and check the spec with `qdash_validate_calibration_spec`.",
        "Present the plan step by step with the reason for each and the checks after it. Running it happens in the QDash web Agent or pi CLI, where each write is approved.",
        READ_ONLY_NOTE,
      ].join("\n"),
  },
];

const BY_NAME = new Map(PROMPTS.map((entry) => [entry.prompt.name, entry]));

/** The prompts `prompts/list` returns. */
export const QDASH_PROMPTS: readonly Prompt[] = PROMPTS.map((entry) => entry.prompt);

/** Every message text the prompts can produce for `args`, for checks of what they name. */
export function promptTexts(args: PromptArguments = {}): string[] {
  return PROMPTS.map((entry) => entry.text(args));
}

/**
 * The `prompts/get` result of `name` with `args`. An unknown prompt, a missing required
 * argument, an unknown argument, or a value that is not one short line is an invalid-params
 * error. The message and the errors quote the caller's name and arguments, so each passes
 * `scrub`.
 */
export function getQDashPrompt(
  name: string,
  args: PromptArguments = {},
  scrub: (text: string) => string = (text) => text,
): GetPromptResult {
  const invalid = (message: string) => new McpError(ErrorCode.InvalidParams, scrub(message));
  const entry = BY_NAME.get(name);
  if (!entry) throw invalid(`Unknown prompt: ${name}`);
  const declared = new Map(
    (entry.prompt.arguments ?? []).map((argument) => [argument.name, argument]),
  );
  const values: Record<string, string> = {};
  for (const [key, raw] of Object.entries(args)) {
    if (!declared.has(key)) {
      throw invalid(`Prompt ${name} has no argument ${key}`);
    }
    const value = raw?.trim() ?? "";
    if (value.length > MAX_ARGUMENT_LENGTH || hasControlCharacter(value)) {
      throw invalid(
        `Argument ${key} must be one line of at most ${MAX_ARGUMENT_LENGTH} characters`,
      );
    }
    if (value) values[key] = value;
  }
  for (const argument of declared.values()) {
    if (argument.required && !values[argument.name]) {
      throw invalid(`Prompt ${name} needs the argument ${argument.name}`);
    }
  }
  return {
    ...(entry.prompt.description ? { description: entry.prompt.description } : {}),
    messages: [{ role: "user", content: { type: "text", text: scrub(entry.text(values)) } }],
  };
}
