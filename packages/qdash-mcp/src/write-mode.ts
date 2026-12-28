/**
 * The opt-out from writes. Both transports offer writes by default: a reviewed write runs only
 * after its user approves that exact call through MCP elicitation, and a client without form
 * elicitation cannot run one at all. An operator who wants a read-only server, which keeps
 * `qdash_give_feedback` as its only write (feedback.ts), sets
 * `QDASH_MCP_READ_ONLY` (or passes `--read-only` to the stdio server). Only `1` and `true`
 * (any case) opt out; anything else, including an unset or empty variable, keeps writes.
 */
export const READ_ONLY_ENV = "QDASH_MCP_READ_ONLY";

/** Whether `env` asks for a read-only server. */
export function readOnlyByEnv(env: Readonly<Record<string, string | undefined>>): boolean {
  const value = env[READ_ONLY_ENV]?.trim().toLowerCase();
  return value === "1" || value === "true";
}
