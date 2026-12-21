/**
 * Tool arguments as a remote caller may send them: the connection arguments (`profile`,
 * `configPath`, `useEnv`) are left out of every offered schema and dropped from every call,
 * whether a client calls the tool directly or a Code Mode script does.
 */
import type { Tool } from "@modelcontextprotocol/sdk/types.js";
import { CONNECTION_ARGUMENT_NAMES } from "@oqtopus-team/pi-qdash/extensions/lib/policy/tool-policy.ts";

const CONNECTION_ARGUMENTS = new Set<string>(CONNECTION_ARGUMENT_NAMES);

/** A JSON copy of `schema` without the connection arguments a remote caller never sets. */
export function remoteInputSchema(schema: unknown): Tool["inputSchema"] {
  // A JSON round trip drops TypeBox's symbol keys and gives the listing its own object.
  const copy = JSON.parse(JSON.stringify(schema)) as Record<string, unknown>;
  const properties = copy.properties as Record<string, unknown> | undefined;
  const required = Array.isArray(copy.required) ? (copy.required as unknown[]) : undefined;
  return {
    ...copy,
    type: "object",
    properties: Object.fromEntries(
      Object.entries(properties ?? {}).filter(([key]) => !CONNECTION_ARGUMENTS.has(key)),
    ) as Record<string, object>,
    ...(required
      ? {
          required: required.filter(
            (key): key is string => typeof key === "string" && !CONNECTION_ARGUMENTS.has(key),
          ),
        }
      : {}),
  };
}

/** The call's arguments without the connection arguments, which the server never honors. */
export function remoteArguments(args: unknown): Record<string, unknown> | undefined {
  if (args === undefined || args === null) return {};
  if (typeof args !== "object" || Array.isArray(args)) return undefined;
  return Object.fromEntries(Object.entries(args).filter(([key]) => !CONNECTION_ARGUMENTS.has(key)));
}

/** A pi-schema validation path (a JSON Pointer) as a dotted path, as pi reports it. */
export function argumentPath(pointer: string): string {
  if (pointer === "") return "root";
  return pointer
    .slice(1)
    .split("/")
    .map((segment) => segment.replace(/~1/g, "/").replace(/~0/g, "~"))
    .join(".");
}

/** Validation errors as the `- path: message` lines a refused call reports. */
export function argumentProblems(errors: ReadonlyArray<{ path: string; message: string }>): string {
  return errors.map((error) => `- ${argumentPath(error.path)}: ${error.message}`).join("\n");
}
