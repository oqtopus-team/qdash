/**
 * What `qdash_execute` answers, and the guarantees on it: every text is scrubbed, a returned
 * non-finite number is an error instead of a silent `null`, and no answer, success or error,
 * is larger than `maxOutputBytes`. Too large an answer is replaced by a smaller one that says
 * what was left out and how large it was; JSON is never sliced.
 */
import type { CodemodeResult } from "@earendil-works/pi-codemode";
import type { CallToolResult } from "@modelcontextprotocol/sdk/types.js";

/** One nested call, as the answer of `qdash_execute` reports it. */
export interface CodeModeCallRecord {
  name: string;
  status: "ok" | "error" | "cancelled" | "refused";
  durationMs: number;
  /** Bytes of data handed to the script (UTF-8 JSON); 0 when none was. */
  bytes: number;
  error?: string;
}

/** A resource limit the script breached; it fails the execution even if the script caught it. */
export interface LimitBreach {
  kind: "call_limit" | "call_result_limit" | "input_limit";
  message: string;
}

/** The smallest `maxOutputBytes` a server may set: room for the bounded error envelope. */
export const MIN_OUTPUT_BYTES = 1024;
/** Longest error message an envelope that had to shrink keeps, in characters. */
const CAPPED_MESSAGE_CHARS = 400;

/** `value` with `scrub` applied to every string in it, keys included. */
export function scrubValue(value: unknown, scrub: (text: string) => string): unknown {
  if (typeof value === "string") return scrub(value);
  if (Array.isArray(value)) return value.map((item) => scrubValue(item, scrub));
  if (value !== null && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value).map(([key, item]) => [scrub(key), scrubValue(item, scrub)]),
    );
  }
  return value;
}

/**
 * Runs inside the VM on the script's return value: serializes it once, refusing a non-finite
 * number (JSON would turn it into `null`, which reads as a missing measurement), and returns
 * the parsed snapshot. `toJSON()` and getters run exactly once, here, and boxed numbers are
 * checked, so nothing can turn non-finite between this check and the sandbox's serialization.
 * The snapshot is serialized once more, as the sandbox does next: a value too large for the heap
 * then fails here, where the failure is recognized as such.
 */
const FINITE_CHECK = `(value) => {
  const paths = new Map();
  const key = (name) => /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(name) ? "." + name : "[" + JSON.stringify(name) + "]";
  // A genuine Number object, by its internal slot: valueOf throws for anything else, such as a
  // plain object whose Symbol.toStringTag says "Number" or one made from Number.prototype.
  const isBoxedNumber = (item) => {
    if (typeof item !== "object" || item === null) return false;
    try {
      Number.prototype.valueOf.call(item);
      return true;
    } catch {
      return false;
    }
  };
  const serialized = JSON.stringify(value, function (name, item) {
    const parent = paths.get(this);
    const path = parent === undefined ? "result" : parent + (Array.isArray(this) ? "[" + name + "]" : key(name));
    const boxed = isBoxedNumber(item);
    const number = typeof item === "number" ? item : boxed ? Number(item) : undefined;
    if (number !== undefined && !Number.isFinite(number)) {
      throw new TypeError(String(number) + " at " + path + ": qdash_execute cannot return a non-finite number, which JSON would turn into null. Return null for a missing value, or a string such as \\"NaN\\" on purpose.");
    }
    // A boxed number is coerced once, here: JSON.stringify would call its valueOf again.
    if (boxed) return number;
    if (item !== null && typeof item === "object") paths.set(item, path);
    return item;
  });
  if (serialized === undefined) return undefined;
  const snapshot = JSON.parse(serialized);
  JSON.stringify(snapshot);
  return snapshot;
}`;

/**
 * Runs inside the VM on what the script or the check of its value threw: replaces QuickJS's own
 * out-of-memory error with `mark`, which the script cannot know. The error's class tells it from
 * another error with the same text; the sandbox reports both as the kind `script`. A script that
 * builds an `InternalError` with that text itself cannot be told apart. Throwing a constant
 * allocates nothing, so it works with a full heap.
 */
const markMemoryLimit = (mark: string) => `(error) => {
  const full = typeof error === "object" && error !== null &&
    Object.getPrototypeOf(error) === InternalError.prototype && error.message === "out of memory";
  throw full ? ${JSON.stringify(mark)} : error;
}`;

/**
 * `code`, the body of an async function, wrapped so its return value is checked for
 * non-finite numbers inside the VM, and so it fails with the message `memoryMark` exactly when
 * the VM ran out of memory. The script starts on line 1, so its line numbers hold.
 */
export function wrappedScript(code: string, memoryMark: string): string {
  return `return (async () => {${code}\n})().then(${FINITE_CHECK}).catch(${markMemoryLimit(memoryMark)});`;
}

function utf8Bytes(text: string): number {
  return Buffer.byteLength(text, "utf8");
}

function capped(message: string): string {
  if (message.length <= CAPPED_MESSAGE_CHARS) return message;
  return `${message.slice(0, CAPPED_MESSAGE_CHARS)}… [message cut at ${CAPPED_MESSAGE_CHARS} of ${message.length} characters to fit the answer limit]`;
}

/**
 * `result` with its text scrubbed and, when that text is larger than `limit` bytes, replaced
 * by the bounded `output_limit` error. Every Code Mode answer passes through it last.
 */
export function boundedResult(
  result: CallToolResult,
  limit: number,
  scrub: (text: string) => string,
): CallToolResult {
  const text = result.content
    .map((block) => (block.type === "text" ? scrub(block.text) : ""))
    .join("\n");
  const bytes = utf8Bytes(text);
  if (bytes <= limit) {
    return { content: [{ type: "text", text }], ...(result.isError ? { isError: true } : {}) };
  }
  return outputLimitError(bytes, limit);
}

/** The error that replaces an answer of `bytes` bytes; always within `limit` (>= MIN_OUTPUT_BYTES). */
function outputLimitError(bytes: number, limit: number, extra?: string): CallToolResult {
  const message = `qdash_execute's answer is ${bytes} bytes, more than the ${limit}-byte limit, so it is left out (not truncated). Return a smaller summary, such as counts, medians, and the IDs of outliers.`;
  const envelope = (detail?: string) =>
    JSON.stringify({
      ok: false,
      error: {
        kind: "output_limit",
        message: detail ? `${message} ${detail}` : message,
        bytes,
        limit,
      },
    });
  const withDetail = extra !== undefined ? envelope(extra) : undefined;
  const text = withDetail && utf8Bytes(withDetail) <= limit ? withDetail : envelope();
  return { content: [{ type: "text", text }], isError: true };
}

/** The answer to one execution, at most `limit` bytes. */
export function executionAnswer(
  result: CodemodeResult,
  calls: CodeModeCallRecord[],
  state: {
    callCount: number;
    inputBytes: number;
    breach: LimitBreach | undefined;
    /** Whether the script failed because its VM ran out of memory. */
    outOfMemory: boolean;
    scrub: (text: string) => string;
    limit: number;
    isolationUnavailable: string;
  },
): CallToolResult {
  const { scrub, limit } = state;
  const output = result.output.map((item) =>
    item.type === "text"
      ? scrub(item.text)
      : "[image omitted: qdash_execute answers with text and JSON only]",
  );
  const stats = { toolCalls: state.callCount, inputBytes: state.inputBytes };
  const trace = calls.map((record) => ({ ...record, durationMs: Math.round(record.durationMs) }));
  let error: { kind: string; message: string } | undefined;
  if (state.breach) {
    error = { kind: state.breach.kind, message: scrub(state.breach.message) };
  } else if (state.outOfMemory) {
    error = { kind: "memory_limit", message: "InternalError: out of memory" };
  } else if (!result.ok) {
    error = describeFailure(result.error, scrub, state.isolationUnavailable);
  }
  const full = error
    ? { ok: false, error, output, calls: trace, stats }
    : {
        ok: true,
        result: result.ok ? scrubValue(result.value, scrub) : undefined,
        output,
        calls: trace,
        stats,
      };
  // Scrubbed once more as serialized, so a secret split across values cannot survive.
  const text = scrub(JSON.stringify(full, null, 2));
  const bytes = utf8Bytes(text);
  if (bytes <= limit)
    return { content: [{ type: "text", text }], ...(error ? { isError: true } : {}) };

  // Too large. Each smaller answer keeps less: first without result and output, then with
  // the script's error cut short, then without the call trace, then the bare limit error.
  const omittedNote = `The ${error ? "partial output" : "result and output"} are left out (not truncated).`;
  const shrunk = (scriptError: { kind: string; message: string } | undefined, withTrace: boolean) =>
    scrub(
      JSON.stringify({
        ok: false,
        error: {
          kind: "output_limit",
          message: `qdash_execute's answer is ${bytes} bytes, more than the ${limit}-byte limit. ${omittedNote} Return a smaller summary, such as counts, medians, and the IDs of outliers.`,
          bytes,
          limit,
        },
        ...(scriptError ? { script_error: scriptError } : {}),
        ...(withTrace
          ? { calls: trace }
          : { calls: `${calls.length} calls (trace left out: too large)` }),
        stats,
      }),
    );
  const cappedError = error ? { kind: error.kind, message: capped(error.message) } : undefined;
  for (const candidate of [
    shrunk(error, true),
    shrunk(cappedError, true),
    shrunk(cappedError, false),
  ]) {
    if (utf8Bytes(candidate) <= limit)
      return { content: [{ type: "text", text: candidate }], isError: true };
  }
  return outputLimitError(
    bytes,
    limit,
    cappedError ? `The script also failed (${cappedError.kind}).` : undefined,
  );
}

function describeFailure(
  error: { kind: string; name?: string; message: string },
  scrub: (text: string) => string,
  isolationUnavailable: string,
): { kind: string; message: string } {
  const message = scrub(error.message);
  switch (error.kind) {
    case "timeout":
      return { kind: "timeout", message: `The script did not finish in time: ${message}` };
    case "aborted":
      return { kind: "aborted", message: `The script was cancelled: ${message}` };
    case "sandbox":
      return { kind: "sandbox", message: `${isolationUnavailable} (${message})` };
    default: {
      const name = error.name ? `${scrub(error.name)}: ` : "";
      return { kind: "script", message: `${name}${message}` };
    }
  }
}
