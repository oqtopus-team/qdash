/**
 * The pi-qdash tools a remote MCP client may list and call. The definitions and handlers are
 * pi-qdash's own (`collectQDashTools`); which of them are offered is pi-qdash's tool policy
 * (`isRemoteReadTool`), so the server keeps no copy of either. Every other tool name is
 * refused when called, whatever the client sends.
 */
import { randomUUID } from "node:crypto";

import { compile, type CoercingValidator, type JsonSchema } from "@earendil-works/pi-schema";
import { formats } from "@earendil-works/pi-schema/formats";
import type { CallToolResult, Tool } from "@modelcontextprotocol/sdk/types.js";
import { runInQDashConnectionScope } from "@oqtopus-team/pi-qdash/extensions/lib/connection/connection-scope.ts";
import { errorText } from "@oqtopus-team/pi-qdash/extensions/lib/connection/errors.ts";
import type { QDashConnection } from "@oqtopus-team/pi-qdash/extensions/lib/connection/qdash-connection.ts";
import {
  CONNECTION_ARGUMENT_NAMES,
  REMOTE_READ_TOOL_NAMES,
  isRemoteReadTool,
  remoteRefusalMessage,
} from "@oqtopus-team/pi-qdash/extensions/lib/policy/tool-policy.ts";
import {
  collectQDashTools,
  runHeadlessQDashTool,
  type QDashToolDefinition,
} from "@oqtopus-team/pi-qdash/extensions/tools/register-tools.ts";

/** The host name pi-qdash reports for calls of this server (`qdash_current_time` names it). */
export const REMOTE_HOST_NAME = "qdash-mcp";

/** Every remote tool only reads QDash as the caller: no write, no state, no world outside QDash. */
export const READ_ONLY_ANNOTATIONS = {
  readOnlyHint: true,
  destructiveHint: false,
  idempotentHint: true,
  openWorldHint: false,
} as const;

const CONNECTION_ARGUMENTS = new Set<string>(CONNECTION_ARGUMENT_NAMES);

interface RemoteTool {
  readonly definition: QDashToolDefinition;
  readonly listing: Tool;
  readonly validator: CoercingValidator<unknown>;
}

/** The offered tools, by name, in pi-qdash's registration order. */
export interface RemoteToolCatalog {
  readonly tools: readonly Tool[];
  has(name: string): boolean;
  call(name: string, args: unknown, options: RemoteCallOptions): Promise<CallToolResult>;
}

export interface RemoteCallOptions {
  /** The caller's connection, used by every QDash request of the call. */
  connect(): Promise<QDashConnection>;
  /** The QDash web UI address for links in the result (else derived from the API URL). */
  webUrl?: string;
  signal?: AbortSignal;
  /** Applied to every text the result carries, such as an error that quotes the token. */
  scrub(text: string): string;
}

// A tool name as pi-qdash's guidance writes one: pi-qdash's own, or another pi package's.
const TOOL_REFERENCE = /\b(?:qdash|qcal)_[a-z0-9_]+\b/g;
// pi CLI wording that means nothing to an MCP client.
const PI_ONLY = /\bpi\b|\btool_search\b|\bcode mode\b/i;

/**
 * The `promptGuidelines` of a tool an MCP client can follow: those naming only offered tools
 * and no pi CLI feature. A guideline that sends the model to a refused or another package's
 * tool would only produce failed calls here.
 */
export function remoteGuidelines(
  guidelines: readonly string[] | undefined,
  offered: (name: string) => boolean = isRemoteReadTool,
): string[] {
  return (guidelines ?? [])
    .map((guideline) => guideline.trim())
    .filter(
      (guideline) =>
        guideline.length > 0 &&
        !PI_ONLY.test(guideline) &&
        [...guideline.matchAll(TOOL_REFERENCE)].every(([name]) => offered(name)),
    );
}

/** `description` with the tool's usable guidelines appended as a "Guidance:" list. */
export function describeRemoteTool(definition: QDashToolDefinition): string {
  const guidelines = remoteGuidelines(definition.promptGuidelines);
  if (guidelines.length === 0) return definition.description;
  return [
    definition.description.trimEnd(),
    "",
    "Guidance:",
    ...guidelines.map((guideline) => `- ${guideline}`),
  ].join("\n");
}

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

function errorResult(text: string): CallToolResult {
  return { content: [{ type: "text", text }], isError: true };
}

/** A pi-qdash result as MCP content: its redacted text and image blocks, nothing else. */
function toCallToolResult(
  result: {
    content: ReadonlyArray<{ type: string; text?: string; data?: string; mimeType?: string }>;
  },
  scrub: (text: string) => string,
): CallToolResult {
  const content: CallToolResult["content"] = [];
  for (const block of result.content) {
    if (block.type === "text" && typeof block.text === "string") {
      content.push({ type: "text", text: scrub(block.text) });
    } else if (
      block.type === "image" &&
      typeof block.data === "string" &&
      typeof block.mimeType === "string"
    ) {
      content.push({ type: "image", data: block.data, mimeType: block.mimeType });
    }
  }
  return { content };
}

/** A pi-schema validation path (a JSON Pointer) as a dotted path, as pi reports it. */
function argumentPath(pointer: string): string {
  if (pointer === "") return "root";
  return pointer
    .slice(1)
    .split("/")
    .map((segment) => segment.replace(/~1/g, "/").replace(/~0/g, "~"))
    .join(".");
}

/**
 * The catalog of the tools pi-qdash registers and its policy lets a remote server offer. A
 * policy-listed tool pi-qdash does not register fails here, so the two cannot drift apart
 * unnoticed.
 */
export function remoteToolCatalog(
  definitions: ReadonlyMap<string, QDashToolDefinition> = collectQDashTools(),
): RemoteToolCatalog {
  for (const name of REMOTE_READ_TOOL_NAMES) {
    if (!definitions.has(name))
      throw new Error(`pi-qdash does not register the remote read tool ${name}`);
  }
  const offered = new Map<string, RemoteTool>();
  for (const [name, definition] of definitions) {
    if (!isRemoteReadTool(name)) continue;
    offered.set(name, {
      definition,
      listing: {
        name,
        title: definition.label,
        description: describeRemoteTool(definition),
        inputSchema: remoteInputSchema(definition.parameters),
        annotations: { title: definition.label, ...READ_ONLY_ANNOTATIONS },
      },
      // The same coercing validation pi applies to a model's call (pi-ai validateToolArguments).
      validator: compile(definition.parameters as JsonSchema, {
        formats,
        coerce: true,
        unresolvedRefs: "reject",
      }),
    });
  }
  const tools = [...offered.values()].map((tool) => tool.listing);

  return {
    tools,
    has: (name) => offered.has(name),
    async call(name, args, options) {
      const tool = offered.get(name);
      // Fail closed: a write, a refused read, or any unknown name never reaches a handler.
      // The name is the caller's text: it is scrubbed like any other text the result carries.
      if (!tool || !isRemoteReadTool(name)) {
        return errorResult(options.scrub(remoteRefusalMessage(name)));
      }
      const remote = remoteArguments(args);
      if (!remote) return errorResult(options.scrub(`Arguments of ${name} must be a JSON object.`));
      const parsed = tool.validator.parse(structuredClone(remote));
      if (!parsed.ok) {
        const problems = parsed.errors
          .map((error) => `- ${argumentPath(error.path)}: ${error.message}`)
          .join("\n");
        return errorResult(options.scrub(`Invalid arguments for ${name}:\n${problems}`));
      }
      // Coercion may add defaults; the connection arguments stay out whatever the schema says.
      const params = remoteArguments(parsed.value) ?? {};
      try {
        const result = await runInQDashConnectionScope(
          { connect: options.connect, ...(options.webUrl ? { webUrl: options.webUrl } : {}) },
          () =>
            runHeadlessQDashTool(tool.definition, randomUUID(), params, {
              hostName: REMOTE_HOST_NAME,
              ...(options.signal ? { signal: options.signal } : {}),
            }),
        );
        return toCallToolResult(result, options.scrub);
      } catch (error) {
        return errorResult(options.scrub(`${name} failed: ${errorText(error)}`));
      }
    },
  };
}
