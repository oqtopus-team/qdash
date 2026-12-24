/** Argument checks, response checks, and polling shared by the `QDashConnection` operations. */
import { setTimeout as sleep } from "node:timers/promises";

import { QDashApiError, QDashValidationError } from "@oqtopus-team/qdash-sdk";

import {
  EXECUTIONS_MAX_PAGE_SIZE,
  type JsonObject,
  type PollOptions,
  type TaskHistoryResponse,
  type TaskResultListResponse,
} from "./qdash-connection-options.js";

export const TASK_RESULTS_PAGE_HINT =
  "QDash returns at most 100 task results per request; request further pages with skip";

export const EXECUTION_TERMINAL = new Set(["completed", "failed", "cancelled", "canceled", "crashed"]);

/** Request options for a generated call, without undefined members. */
export function defined<T extends Record<string, unknown>>(values: T): T {
  return Object.fromEntries(Object.entries(values).filter(([, value]) => value !== undefined && value !== null)) as T;
}

/** Throw before any request when an optional option is not an integer within bounds. */
export function checkInteger(
  name: string,
  value: number | undefined,
  minimum: number,
  maximum: number | undefined,
  hint?: string,
): void {
  if (value === undefined) return;
  if (Number.isInteger(value) && value >= minimum && (maximum === undefined || value <= maximum)) return;
  const range = maximum === undefined ? `${minimum} or more` : `from ${minimum} to ${maximum}`;
  throw new QDashValidationError(
    `${name} must be an integer ${range} (got ${String(value)})${hint ? `. ${hint}.` : "."}`,
    {
      body: { field: name, value },
    },
  );
}

const EXECUTION_LIST_OPTIONS = new Set(["chipId", "skip", "limit", "date", "timezone"]);

function isIntegerIn(value: unknown, minimum: number, maximum?: number): boolean {
  return (
    Number.isInteger(value) && (value as number) >= minimum && (maximum === undefined || (value as number) <= maximum)
  );
}

/**
 * Why `listExecutions` options other than `chipId` cannot be sent, one message per problem;
 * empty when they can. `GET /executions` lists one chip's executions by page (`skip`, `limit`)
 * and start day (`date`, `timezone`) only, so a supplied `flowName`, `status` or other option
 * is a problem rather than silently dropped. An option set to `undefined` counts as omitted.
 */
export function executionListProblems(options: Readonly<Record<string, unknown>>): string[] {
  const problems: string[] = [];
  const supplied = (key: string) => options[key] !== undefined;
  const unsupported = ["flowName", "status"].filter(supplied);
  if (unsupported.length > 0) {
    problems.push(
      `${unsupported.join(" and ")} cannot filter executions: QDash lists a chip's executions only by page (skip, limit) and day (date, timezone); filter the returned rows by flow_name or status instead`,
    );
  }
  const unknown = Object.keys(options).filter(
    (key) => supplied(key) && key !== "flowName" && key !== "status" && !EXECUTION_LIST_OPTIONS.has(key),
  );
  if (unknown.length > 0)
    problems.push(
      `${unknown.join(", ")} ${unknown.length === 1 ? "is not an option" : "are not options"} of listExecutions`,
    );
  if (supplied("limit") && !isIntegerIn(options.limit, 1, EXECUTIONS_MAX_PAGE_SIZE)) {
    problems.push(
      `limit must be an integer from 1 to ${EXECUTIONS_MAX_PAGE_SIZE} (got ${JSON.stringify(options.limit)})`,
    );
  }
  if (supplied("skip") && !isIntegerIn(options.skip, 0)) {
    problems.push(`skip must be an integer of 0 or more (got ${JSON.stringify(options.skip)})`);
  }
  if (supplied("date") && !(typeof options.date === "string" && /^\d{8}$/.test(options.date))) {
    problems.push(`date must be YYYYMMDD (got ${JSON.stringify(options.date)})`);
  }
  if (supplied("timezone") && !(typeof options.timezone === "string" && options.timezone.trim() !== "")) {
    problems.push(`timezone must be a non-empty IANA time zone name (got ${JSON.stringify(options.timezone)})`);
  }
  return problems;
}

export function requireText(field: string, value: unknown, purpose: string): string {
  if (typeof value === "string" && value.trim() !== "") return value;
  throw new QDashValidationError(`${field} is required to ${purpose}.`, { body: { field, value } });
}

export function checkTaskHistoryOptions(
  options: Readonly<Record<string, unknown>>,
  target: "qid" | "couplingId",
): void {
  const supplied = Object.keys(options).filter((key) => options[key] !== undefined);
  const problems: string[] = [];
  if (supplied.includes("date")) {
    problems.push(
      `date cannot filter a task history: it returns every result of the task for one target, newest first. Omit date, or use listTaskResults({ chipId, ${target === "qid" ? "qid" : "qid: couplingId"}, taskName, startFrom, startTo }) for one period`,
    );
  }
  const unknown = supplied.filter((key) => key !== "date" && !["chipId", "task", target].includes(key));
  if (unknown.length > 0)
    problems.push(
      `${unknown.join(", ")} ${unknown.length === 1 ? "is not an option" : "are not options"} of a task history`,
    );
  if (problems.length > 0) throw new QDashValidationError(`${problems.join("; ")}.`, { body: { problems } });
}

/** The history, or an error naming what is wrong; never an empty history in place of a malformed one. */
export function checkTaskHistory(payload: unknown, route: string): TaskHistoryResponse {
  const body = payload as Partial<TaskHistoryResponse> | null;
  const problems: string[] = [];
  if (!body || typeof body !== "object" || Array.isArray(body)) problems.push("the body is not an object");
  else {
    if (typeof body.name !== "string") problems.push("name is not a string");
    if (!body.data || typeof body.data !== "object" || Array.isArray(body.data)) problems.push("data is not an object");
    else if (Object.values(body.data).some((entry) => !entry || typeof entry !== "object" || Array.isArray(entry))) {
      problems.push("a data entry is not an object");
    }
  }
  if (problems.length > 0)
    throw new QDashApiError(`Unexpected GET ${route} response: ${problems.join("; ")}`, { body: payload });
  return body as TaskHistoryResponse;
}

/** The page, or an error naming what is missing; never an empty page in place of a malformed one. */
export function checkTaskResultPage(payload: unknown): TaskResultListResponse {
  const page = payload as Partial<TaskResultListResponse> | null;
  const problems: string[] = [];
  if (!page || typeof page !== "object") problems.push("the body is not an object");
  else {
    if (!Array.isArray(page.items)) problems.push("items is not an array");
    else if (page.items.some((item) => !item || typeof item.task_id !== "string"))
      problems.push("an item has no task_id");
    if (!Number.isInteger(page.total)) problems.push("total is not an integer");
  }
  if (problems.length > 0)
    throw new QDashApiError(`Unexpected GET /task-results response: ${problems.join("; ")}`, { body: payload });
  return page as TaskResultListResponse;
}

export function filenameFromPath(path: string): string | undefined {
  return path.split("/").filter(Boolean).at(-1);
}

/** The media type a figure path names by its extension; `application/octet-stream` otherwise. */
export function mediaTypeForPath(path: string): string {
  const lower = path.toLowerCase();
  if (lower.endsWith(".png")) return "image/png";
  if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) return "image/jpeg";
  if (lower.endsWith(".gif")) return "image/gif";
  if (lower.endsWith(".webp")) return "image/webp";
  if (lower.endsWith(".svg")) return "image/svg+xml";
  if (lower.endsWith(".json")) return "application/json";
  return "application/octet-stream";
}

// Raster formats model APIs and the TUI take as images. SVG is a vector document they reject,
// so an SVG figure is handled as text.
const VISION_IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/gif", "image/webp"]);

/** Whether a figure of this media type can be attached as an image a model can see. */
export function isVisionImageType(mediaType: string): boolean {
  return VISION_IMAGE_TYPES.has(mediaType.split(";")[0].trim().toLowerCase());
}

/** A response body as JSON when it parses, else as text; undefined when empty. */
export async function responseBody(response: Response): Promise<unknown> {
  if (response.status === 204) return undefined;
  const text = await response.text();
  if (!text) return undefined;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

/**
 * Read until `done` accepts a value, pausing `pollIntervalSeconds` (default 0.5) between reads;
 * the error from `timedOut` once `timeoutSeconds` (default `defaultTimeoutSeconds`) have passed.
 * `read` may answer undefined for "not there yet". The signal stops the pause between reads.
 */
export async function pollUntil<T>(
  options: PollOptions,
  defaultTimeoutSeconds: number,
  read: () => Promise<T | undefined>,
  done: (value: T) => boolean,
  timedOut: (timeoutSeconds: number) => Error,
): Promise<T> {
  const timeoutSeconds = options.timeoutSeconds ?? defaultTimeoutSeconds;
  const pollIntervalSeconds = options.pollIntervalSeconds ?? 0.5;
  if (timeoutSeconds < 0 || pollIntervalSeconds < 0) {
    throw new RangeError("Polling timeout and interval must be non-negative");
  }
  const deadline = Date.now() + timeoutSeconds * 1_000;
  while (true) {
    const value = await read();
    if (value !== undefined && done(value)) return value;
    if (Date.now() >= deadline) throw timedOut(timeoutSeconds);
    await pause(pollIntervalSeconds, options.signal);
  }
}

function pause(seconds: number, signal: AbortSignal | undefined): Promise<void> {
  return sleep(seconds * 1_000, undefined, signal ? { signal } : {}).then(
    () => undefined,
    (error: unknown) => {
      throw signal?.aborted ? (signal.reason ?? error) : error;
    },
  );
}

/** Whether a record is one of `QDashApi`'s responses as an object. */
export function isRecord(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
