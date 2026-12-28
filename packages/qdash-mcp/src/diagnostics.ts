/**
 * Keeping the local stdio server's credentials out of what it prints: the secrets known from
 * the environment and the selected profile, the bearer tokens a session obtains while it runs,
 * and a standard-error writer that replaces all of them.
 */
import { format } from "node:util";
import type { Writable } from "node:stream";

import { scrubSecrets } from "@oqtopus-team/pi-qdash/extensions/lib/connection/connection-secrets.ts";

export { secretTrackingFetch } from "@oqtopus-team/pi-qdash/extensions/lib/connection/connection-secrets.ts";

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

  /**
   * Write the JSON line of a tool call (telemetry.ts). Only the client's name, the one text in it
   * that is not the server's own, may hold a secret, and is then left out: a short secret such as
   * `0` would otherwise be replaced inside the numbers.
   */
  writeEvent(line: string): void {
    const event = JSON.parse(line, (key, value: unknown) =>
      key === "client_name" && typeof value === "string" && this.scrub(value) !== value
        ? undefined
        : value,
    ) as unknown;
    this.#stderr.write(`${JSON.stringify(event)}\n`);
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
