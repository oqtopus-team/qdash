/**
 * Plain-text descriptions of a chat turn's progress: step titles, the current activity, and
 * durations. They hold no rendering dependencies, so the always-mounted chat status line can
 * use them without pulling the trace and markdown renderers into the app shell.
 */

import { useEffect, useState } from "react";
import type { TraceStep } from "@/types/agentChat";

type ToolStep = Extract<TraceStep, { kind: "tool" }>;

/** The tool that asks the configured classifier model (agent-runtime classify-tool.ts). */
export const CLASSIFY_TOOL = "classify";

/** The tool that runs a JavaScript script calling read-only QDash tools (agent-runtime codemode.ts). */
export const CODEMODE_TOOL = "codemode";

/** The value as a plain object, or null for anything else. */
export function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

/** The value if it is a string. */
export function asString(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

/** Words that only set up the command that follows them. */
const COMMAND_PREFIXES = new Set(["sudo", "env", "time", "nohup", "exec", "command"]);

/**
 * The program a shell command runs, for a short row title: `bun` for
 * `cd ui && bun run test`. It reads only the first line and skips a leading
 * `cd`, environment assignments and wrapper words; anything it does not
 * recognise as a plain program name gives null, so the caller falls back to a
 * generic title instead of showing a fragment of the command.
 */
export function commandName(command: string | undefined): string | null {
  if (!command) return null;
  const line = command.split("\n").find((l) => l.trim()) ?? "";
  // This is a display hint, not a shell parser. Quoting, escapes and expansion
  // can hide whitespace or separators inside values; never display their fragments.
  if (/["'`\\$]/.test(line)) return null;
  for (const segment of line.split(/&&|\|\||;|\|/)) {
    const words = segment.trim().split(/\s+/).filter(Boolean);
    while (words.length > 0 && (/^\w+=/.test(words[0]) || COMMAND_PREFIXES.has(words[0]))) {
      words.shift();
    }
    const program = words[0]?.split("/").pop();
    if (!program || program === "cd") continue;
    return /^[\w][\w.+-]{0,31}$/.test(program) ? program : null;
  }
  return null;
}

/** The row's title: what the step is doing to what, in the user's terms. */
export function stepTitle(step: ToolStep): string {
  const args = asRecord(step.status === "drafting" ? step.draft : step.args);
  const path = asString(args?.path);
  const name = asString(args?.name);
  const drafting = step.status === "drafting";
  if (step.status === "cancelled") {
    // The turn ended while the call was being written; nothing was made or run.
    switch (step.tool) {
      case "bash":
        return "Command not run";
      case "write":
        return `Not written${path ? ` ${path}` : ""}`;
      case "edit":
        return `Not edited${path ? ` ${path}` : ""}`;
      case "read":
        return `Not read${path ? ` ${path}` : ""}`;
      case CODEMODE_TOOL:
        return "Script not run";
      default:
        return `${step.label} (not called)`;
    }
  }
  switch (step.tool) {
    case "bash": {
      if (drafting) return "Writing a command";
      const program = commandName(asString(args?.command));
      const verb = step.status === "running" ? "Running" : "Ran";
      return `${verb} ${program ?? "a command"}`;
    }
    case "write":
      return `${drafting || step.status === "running" ? "Writing" : "Wrote"}${path ? ` ${path}` : ""}`;
    case "edit":
      return `${drafting || step.status === "running" ? "Editing" : "Edited"}${path ? ` ${path}` : ""}`;
    case "read":
      return `${step.status === "done" || step.status === "error" ? "Read" : "Reading"}${path ? ` ${path}` : ""}`;
    case CODEMODE_TOOL:
      return drafting
        ? "Writing a script"
        : step.status === "running"
          ? "Running a script"
          : step.status === "error"
            ? "Script failed"
            : "Ran a script";
    case "qdash_save_flow":
      return drafting ? `Writing flow${name ? ` ${name}` : ""}` : step.label;
    case CLASSIFY_TOOL: {
      if (drafting) return "Writing a classification question";
      if (step.status === "running") return "Classifying";
      if (step.status === "error") return "Classification failed";
      const outcome = step.classification?.outcome;
      const category = step.classification?.category;
      if (step.status === "done" && outcome === "classified" && category) {
        return `Classified as ${category}`;
      }
      if (step.status === "done" && outcome === "ambiguous") return "Classification unclear";
      return step.status === "done" ? "Classified" : step.label;
    }
    // The waiting tools: while running, the turn is parked on QDash, not working.
    case "qdash_wait_agent_intervention":
      if (step.status === "running") return "Waiting for the expert's answer";
      return step.status === "done" ? "Expert answer received" : step.label;
    case "qdash_wait_agent_action":
      if (step.status === "running") return "Waiting for the calibration step to finish";
      return step.status === "done" ? "Calibration step ended" : step.label;
    case "qdash_wait_execution":
      if (step.status === "running") return "Waiting for the execution to finish";
      return step.status === "done" ? "Execution ended" : step.label;
    default:
      return drafting ? `Writing a ${step.label.toLowerCase()} call` : step.label;
  }
}

export function formatDuration(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s}s`;
  return `${Math.floor(s / 60)}m ${s % 60}s`;
}

/** Re-render once per second while something is running, for live timers. */
export function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [active]);
  return now;
}

/** What an active tool call is doing, phrased as an ongoing activity. */
function toolActivity(step: ToolStep): string {
  const title = stepTitle(step);
  // Tools without a phrased title fall back to their label, which names no action.
  return title === step.label ? `Running ${step.label}` : title;
}

function activeTools(steps: TraceStep[]): ToolStep[] {
  return steps.filter(
    (s): s is ToolStep => s.kind === "tool" && (s.status === "drafting" || s.status === "running"),
  );
}

function isThinking(steps: TraceStep[]): boolean {
  return steps.some((s) => s.kind === "thinking" && s.endedAt === undefined);
}

/**
 * The one thing the streaming turn is doing now, read from its steps: a call
 * being written or run, a thought, or the answer. Between events it is what the
 * server last said it was doing, or null when it has said nothing.
 */
export function currentActivity(steps: TraceStep[], statusMessage: string | null): string | null {
  const active = activeTools(steps);
  if (active.length > 1) {
    const running = active.filter((s) => s.status === "running").length;
    return running > 1 ? `Running ${running} tools` : toolActivity(active[active.length - 1]);
  }
  if (active.length === 1) return toolActivity(active[0]);
  if (isThinking(steps)) return "Thinking";
  const last = steps[steps.length - 1];
  if (last?.kind === "text" && last.text) return "Writing the answer";
  return statusMessage;
}

/** How long a turn may send nothing before the footer says when it last did. */
export const QUIET_AFTER_MS = 30_000;

/** Whether a row of the live trace already shows what the turn is doing. */
export function activityShownInTrace(steps: TraceStep[]): boolean {
  return activeTools(steps).length > 0 || isThinking(steps);
}
