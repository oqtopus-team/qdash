/**
 * The `--host` and `--port` options of the HTTP servers QDash ships as executables, each with
 * the environment variables it falls back to. A refused value is never repeated in a message:
 * it may be a credential pasted into the wrong place.
 */
import { isIP } from "node:net";

export type Environment = Readonly<Record<string, string | undefined>>;

export type ListenArgs =
  | { kind: "run"; host?: string; port?: number }
  | { kind: "help" }
  | { kind: "error"; message: string };

/** The non-blank value of the first of `names` that `env` sets, with its name. */
function firstSet(env: Environment, names: readonly string[]): [string, string] | undefined {
  for (const name of names) {
    const value = env[name]?.trim();
    if (value) return [name, value];
  }
  return undefined;
}

/** Whether `value` is an IP address or a host name, and so no URL pasted by mistake. */
export function isHost(value: string): boolean {
  return isIP(value) !== 0 || /^[A-Za-z0-9]([A-Za-z0-9._-]{0,251}[A-Za-z0-9])?$/.test(value);
}

/** Parse `argv`: an option wins over its variables, the first of which that is set wins. */
export function parseListenArgs(
  argv: readonly string[],
  env: Environment,
  variables: { readonly host: readonly string[]; readonly port: readonly string[] },
): ListenArgs {
  const error = (message: string): ListenArgs => ({ kind: "error", message });
  const given = new Map<string, string>();
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index] ?? "";
    const equals = arg.startsWith("--") ? arg.indexOf("=") : -1;
    const flag = equals === -1 ? arg : arg.slice(0, equals);
    if (flag === "--help" || flag === "-h") return { kind: "help" };
    if (flag !== "--host" && flag !== "--port") {
      // Only the name of an option is repeated: anything else may be a pasted credential.
      return error(
        /^--?[a-z][a-z-]*$/i.test(flag) ? `unknown option: ${flag}` : "unexpected argument",
      );
    }
    if (given.has(flag)) return error(`${flag} is given more than once`);
    const value = equals === -1 ? argv[(index += 1)] : arg.slice(equals + 1);
    if (!value || (equals === -1 && value.startsWith("--"))) return error(`${flag} needs a value`);
    given.set(flag, value);
  }
  const option = (flag: string): [string, string] | undefined => {
    const value = given.get(flag);
    return value === undefined ? undefined : [flag, value];
  };
  const host = option("--host") ?? firstSet(env, variables.host);
  if (host && !isHost(host[1])) {
    return error(`${host[0]} must be an IP address or a host name, without a scheme or port`);
  }
  const port = option("--port") ?? firstSet(env, variables.port);
  if (port && !(/^\d{1,5}$/.test(port[1]) && Number(port[1]) < 65536)) {
    return error(`${port[0]} must be a port between 0 and 65535`);
  }
  return {
    kind: "run",
    ...(host ? { host: host[1] } : {}),
    ...(port ? { port: Number(port[1]) } : {}),
  };
}
