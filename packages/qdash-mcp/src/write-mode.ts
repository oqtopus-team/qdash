/**
 * The opt-in to writes. Both transports are read-only unless their operator opts in: the
 * remote endpoint with `QDASH_MCP_ENABLE_WRITES` in the server's environment, the local stdio
 * server with `--enable-writes` or the same variable. Only `1` and `true` (any case) opt in;
 * anything else, including an unset or empty variable, keeps the server read-only.
 */
export const ENABLE_WRITES_ENV = "QDASH_MCP_ENABLE_WRITES";

/** Whether `env` opts in to writes. */
export function writesEnabledByEnv(env: Readonly<Record<string, string | undefined>>): boolean {
  const value = env[ENABLE_WRITES_ENV]?.trim().toLowerCase();
  return value === "1" || value === "true";
}
