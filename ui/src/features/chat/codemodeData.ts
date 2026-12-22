/**
 * What a Code Mode step holds, read apart: the script the model wrote, what the script printed,
 * and the tool calls it made. The runtime lists the calls on `tool_end` (`codemodeCalls`) and,
 * for older chats, also appends them to the output as a `Tool calls:` footer; a session stored
 * before the list existed has only that footer, so the calls are parsed back out of it.
 */

import type { CodemodeCall, TraceStep } from "@/types/agentChat";
import { asRecord, asString } from "@/features/chat/traceActivity";

type ToolStep = Extract<TraceStep, { kind: "tool" }>;

export interface CodemodeData {
  /** The JavaScript the model wrote, as far as it has been written. */
  script: string | undefined;
  /** What the script printed or returned, without the call footer; empty when nothing. */
  output: string;
  /** The tool calls the script made, in order; capped by the runtime, so maybe not all. */
  calls: CodemodeCall[];
  /** How many calls the script made, including any `calls` leaves off. */
  total: number;
  /** How many of all the script's calls failed, including any `calls` leaves off. */
  failed: number;
}

// One footer line, as `nestedCallSummary` in agent-runtime events.ts writes it:
// `<status padded to 9> <name>[ (<n> ms)][: <error>]`.
const CALL_LINE = /^(\S+)\s+(\S+?)(?: \((\d+) ms\))?(?:: (.*))?$/;
const FOOTER_HEADER = /^Tool calls: (\d+)(?:, (\d+) failed)?$/;

function parseCallLine(line: string): CodemodeCall | null {
  const match = CALL_LINE.exec(line);
  if (!match) return null;
  const [, status, name, duration, error] = match;
  return {
    name,
    status,
    ...(duration !== undefined ? { durationMs: Number(duration) } : {}),
    ...(error ? { error } : {}),
  };
}

/**
 * Splits a script's output into what it printed and the call footer the runtime appended,
 * with the counts the footer's header gives (the runtime may list fewer lines than that).
 * Only a footer at the very end, every line of which reads as a call, counts: a script that
 * prints `Tool calls:` itself keeps that text.
 */
export function splitCodemodeOutput(output: string | undefined): {
  stdout: string;
  calls: CodemodeCall[];
  total?: number;
  failed?: number;
} {
  if (!output) return { stdout: "", calls: [] };
  const lines = output.split("\n");
  for (let start = lines.length - 1; start >= 0; start--) {
    const header = FOOTER_HEADER.exec(lines[start]);
    if (!header) continue;
    const calls = lines.slice(start + 1).map(parseCallLine);
    if (calls.length === 0 || calls.some((call) => call === null)) break;
    // The footer follows the printed text after a blank line, or stands alone.
    if (start > 0 && lines[start - 1] !== "") break;
    const stdout = lines
      .slice(0, Math.max(0, start - 1))
      .join("\n")
      .trimEnd();
    return {
      stdout,
      calls: calls.filter((call): call is CodemodeCall => call !== null),
      total: Number(header[1]),
      failed: Number(header[2] ?? 0),
    };
  }
  return { stdout: output, calls: [] };
}

/**
 * What a script printed, given the calls the runtime listed beside its output. The footer
 * always ends the output, so when the output was cut short (it starts with `…`) and no footer
 * header is left, the cut fell inside the footer: an older runtime could keep only the tail
 * of its call lines, none of which the script printed.
 */
function printedOutput(
  output: string | undefined,
  { stdout, total }: ReturnType<typeof splitCodemodeOutput>,
): string {
  if (total === undefined && output?.startsWith("…")) {
    return output.split("\n").some((line) => line.startsWith("Tool calls: ")) ? stdout : "";
  }
  return stdout;
}

/** A Code Mode step's script, printed output, and tool calls. */
export function codemodeData(step: ToolStep): CodemodeData {
  const args = asRecord(step.status === "drafting" ? step.draft : step.args);
  const listed = step.codemodeCalls?.length ? step.codemodeCalls : undefined;
  const footer = splitCodemodeOutput(step.output);
  const calls = listed ?? footer.calls;
  const counted = calls.filter((call) => call.status === "error").length;
  // A capped list carries the true counts; a footer's header gives them for older chats.
  const total = listed ? step.codemodeCallsTotal : footer.total;
  const failed = listed ? step.codemodeCallsFailed : footer.failed;
  return {
    script: asString(args?.code),
    output: listed ? printedOutput(step.output, footer) : footer.stdout,
    calls,
    total: Math.max(calls.length, total ?? 0),
    failed: Math.max(counted, failed ?? 0),
  };
}

/**
 * One line saying why a failed script failed, or null when it did not fail: the last line it
 * printed (where an uncaught error lands), else the first failed call's error.
 */
export function codemodeFailure(step: ToolStep, data: CodemodeData): string | null {
  if (step.status !== "error") return null;
  const last = data.output
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .pop();
  const failedCall = data.calls.find((call) => call.status === "error");
  const line =
    last ?? (failedCall ? `${failedCall.name}: ${failedCall.error ?? "failed"}` : undefined);
  if (!line) return null;
  return line.length > 160 ? `${line.slice(0, 160)}…` : line;
}

/** A tool name in words: `qdash_get_qubit` reads `Get qubit`. */
export function callLabel(name: string): string {
  const words = name.replace(/^qdash_/, "").replace(/_/g, " ");
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : name;
}
