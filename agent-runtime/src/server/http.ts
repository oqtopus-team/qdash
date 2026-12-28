import { randomBytes, timingSafeEqual } from "node:crypto";
import {
  chmodSync,
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import type { ServerResponse } from "node:http";
import { basename, dirname, join } from "node:path";

/** Load the deployment secret; explicit credentials support standalone runtimes. */
export function runtimeToken(env: NodeJS.ProcessEnv = process.env): string | undefined {
  return (
    env.AGENT_RUNTIME_TOKEN ||
    (env.AGENT_RUNTIME_TOKEN_FILE
      ? readFileSync(env.AGENT_RUNTIME_TOKEN_FILE, "utf8").trim()
      : undefined)
  );
}

/**
 * Create the deployment secret at AGENT_RUNTIME_TOKEN_FILE on first boot, so no
 * separate init container is needed; the API reads the same file from a shared
 * volume. An explicit AGENT_RUNTIME_TOKEN, or no file path, leaves nothing to do.
 * An existing file is kept, so the secret survives restarts.
 */
export function ensureRuntimeTokenFile(env: NodeJS.ProcessEnv = process.env): void {
  const tokenPath = env.AGENT_RUNTIME_TOKEN_FILE;
  if (env.AGENT_RUNTIME_TOKEN || !tokenPath) return;
  if (!existsSync(tokenPath)) {
    mkdirSync(dirname(tokenPath), { recursive: true });
    // Write beside the target and rename, so a reader never sees a partial secret.
    const temporary = join(dirname(tokenPath), `.${basename(tokenPath)}.${process.pid}.tmp`);
    try {
      writeFileSync(temporary, randomBytes(32).toString("hex"), { mode: 0o400 });
      chmodSync(temporary, 0o400);
      renameSync(temporary, tokenPath);
    } finally {
      rmSync(temporary, { force: true });
    }
  }
  if (!readFileSync(tokenPath, "utf8").trim()) {
    throw new Error("Runtime credential file is empty");
  }
}

/** Safe client-facing failure raised while validating an HTTP request. */
export class RequestError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "RequestError";
  }
}

/** Read and parse a bounded JSON request body. */
export async function readJsonBody<T>(body: AsyncIterable<unknown>, maxBytes: number): Promise<T> {
  const chunks: Buffer[] = [];
  let bytes = 0;
  for await (const chunk of body) {
    const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk as Uint8Array);
    bytes += buffer.length;
    if (bytes > maxBytes) {
      throw new RequestError(413, "request body is too large");
    }
    chunks.push(buffer);
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString("utf8")) as T;
  } catch {
    throw new RequestError(400, "request body must be valid JSON");
  }
}

/** Compare a bearer credential without leaking matching-prefix timing. */
export function hasBearerToken(
  authorization: string | undefined,
  token: string | undefined,
): boolean {
  if (!authorization?.startsWith("Bearer ") || !token) return false;
  const actual = Buffer.from(authorization.slice("Bearer ".length));
  const expected = Buffer.from(token);
  return actual.length === expected.length && timingSafeEqual(actual, expected);
}

/** Send one JSON response. */
export function sendJson(res: ServerResponse, status: number, body: unknown): void {
  res.writeHead(status, { "Content-Type": "application/json" });
  res.end(JSON.stringify(body));
}
