/**
 * Keeping the local stdio server's credentials out of what it prints: the secrets known from
 * the environment and the selected profile, the bearer tokens a session obtains while it runs,
 * and a standard-error writer that replaces all of them.
 */
import { format } from "node:util";
import type { Writable } from "node:stream";

import { scrubSecrets } from "./auth.ts";

type Environment = Readonly<Record<string, string | undefined>>;

/** Environment variables whose values are credentials, whichever connection is selected. */
const ENVIRONMENT_SECRET_NAMES = [
  "QDASH_TOKEN",
  "QDASH_API_TOKEN",
  "QDASH_PASSWORD",
  "QDASH_CF_ACCESS_CLIENT_SECRET",
] as const;

/** The credential values of `env`, including the password `QDASH_PASSWORD_ENV` points at. */
export function environmentSecrets(env: Environment): string[] {
  const passwordEnv = env.QDASH_PASSWORD_ENV?.trim();
  const names: string[] = [...ENVIRONMENT_SECRET_NAMES, ...(passwordEnv ? [passwordEnv] : [])];
  return names
    .map((name) => env[name])
    .filter((value): value is string => typeof value === "string" && value.length > 0);
}

function bearerToken(headers: Headers): string | undefined {
  const match = /^Bearer\s+(.+)$/is.exec(headers.get("authorization") ?? "");
  const token = match?.[1]?.trim();
  return token ? token : undefined;
}

function requestPath(input: Request | string | URL): string {
  const url = input instanceof Request ? input.url : String(input);
  try {
    return new URL(url).pathname;
  } catch {
    return url;
  }
}

/**
 * A fetch that adds to `secrets` every bearer token sent through it and every `access_token`
 * a sign-in (`/auth/login`) returns, so that tokens issued after startup, such as a
 * username/password sign-in's, are scrubbed like the configured ones.
 */
export function secretTrackingFetch(base: typeof fetch, secrets: Set<string>): typeof fetch {
  const record = (token: unknown) => {
    if (typeof token === "string" && token.length > 0) secrets.add(token);
  };
  return (async (input: Request | string | URL, init?: RequestInit): Promise<Response> => {
    if (input instanceof Request) record(bearerToken(input.headers));
    if (init?.headers) record(bearerToken(new Headers(init.headers)));
    const response = await base(input, init);
    if (requestPath(input).endsWith("/auth/login")) {
      try {
        const body: unknown = await response.clone().json();
        if (typeof body === "object" && body !== null && "access_token" in body) {
          record(body.access_token);
        }
      } catch {
        // Not JSON: there is no token to learn, and the SDK reports the failed sign-in.
      }
    }
    return response;
  }) as typeof fetch;
}

/**
 * Standard error with every known secret replaced. Sources are read at each write, so a set
 * that grows later, such as a session's issued tokens, is covered once it is watched.
 */
export class StdioDiagnostics {
  readonly #stderr: Writable;
  readonly #sources: Iterable<string>[];

  constructor(stderr: Writable, env: Environment) {
    this.#stderr = stderr;
    this.#sources = [environmentSecrets(env)];
  }

  /** Scrub the values of `secrets`, as they are at each write, from now on. */
  watch(secrets: Iterable<string>): void {
    this.#sources.push(secrets);
  }

  scrub(text: string): string {
    return scrubSecrets(
      text,
      this.#sources.flatMap((source) => [...source]),
    );
  }

  write(text: string): void {
    this.#stderr.write(this.scrub(text));
  }
}

type ConsoleMethod = "log" | "info" | "debug" | "warn" | "error";
const CONSOLE_METHODS: readonly ConsoleMethod[] = ["log", "info", "debug", "warn", "error"];

/**
 * Send `target`'s output to `diagnostics`: standard output belongs to the MCP protocol, and
 * whatever a dependency prints must be scrubbed like the server's own messages.
 */
export function redirectConsole(
  diagnostics: StdioDiagnostics,
  target: Pick<Console, ConsoleMethod> = console,
): void {
  const write = (...args: unknown[]) => diagnostics.write(`${format(...args)}\n`);
  for (const method of CONSOLE_METHODS) target[method] = write;
}
