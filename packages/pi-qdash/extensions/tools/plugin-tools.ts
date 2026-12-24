import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import type { QDashApi } from "@oqtopus-team/qdash-sdk";
import { Type } from "typebox";

import { requireWriteApproval, type WriteApprovalContext } from "../lib/approval/write-approval.js";
import { throwIfWriteCancelled } from "../lib/connection/abort.js";
import type { QDashConnection } from "../lib/connection/qdash-connection.js";
import { isSecretKey, REDACTED, redactCredentialText, redactCredentials } from "../lib/query/credential-redaction.js";
import { toTextToolResult, toToolResult } from "../lib/query/results.js";
import { connectionParams } from "../lib/query/tool-params.js";

/**
 * The agent tools that installed QDash plugins contribute with `AgentToolSpec`.
 *
 * `qdash_list_plugin_tools` lists them from `GET /plugins/agent-tools`, and
 * `qdash_invoke_plugin_tool` runs one through
 * `POST /plugins/agent-tools/{plugin_id}/{tool_name}/invoke`. QDash checks the
 * arguments against the tool's input schema and runs it as the signed-in user.
 *
 * A plugin marks a tool that changes state with `read_only=False`. Invoking
 * such a tool needs the user's approval like any other QDash write; a
 * read-only tool runs without one. A tool the listing does not show is
 * refused, so its read-only flag is always known before it runs. A call made
 * without approval asks QDash to require a read-only tool, so an instance that
 * reports a write when it is built to run is refused (409) rather than run.
 */

type ConnectionParams = { profile?: string; configPath?: string; useEnv?: boolean };

export type InvokePluginToolParams = ConnectionParams & {
  pluginId: string;
  toolName: string;
  arguments?: Record<string, unknown>;
};

type PluginToolClient = Pick<QDashConnection, "listPluginAgentTools" | "invokePluginAgentTool">;

export type PluginToolDependencies = {
  makeClient(params: ConnectionParams): Promise<PluginToolClient>;
};

// Schema keywords that carry example or fixed values rather than structure.
const VALUE_KEYWORDS = new Set(["default", "examples", "example", "const"]);

/**
 * `schema` with credentials redacted from its values while its structure stays intact:
 * argument names, types, and `required` lists are kept. A `default`, `examples`, or `const`
 * of an argument named like a credential (password, token, ...) is replaced whole; any
 * other value and every description has credentials written inside it redacted.
 */
export function redactSchemaCredentials(schema: unknown): unknown {
  const walk = (node: unknown, secret: boolean): unknown => {
    if (typeof node === "string") return redactCredentialText(node);
    if (Array.isArray(node)) return node.map((item) => walk(item, secret));
    if (!node || typeof node !== "object") return node;
    return Object.fromEntries(
      Object.entries(node as Record<string, unknown>).map(([key, child]) => {
        if (VALUE_KEYWORDS.has(key)) return [key, secret ? REDACTED : redactCredentials(child)];
        if ((key === "properties" || key === "patternProperties") && child && typeof child === "object") {
          return [
            key,
            Object.fromEntries(
              Object.entries(child as Record<string, unknown>).map(([name, property]) => [
                name,
                walk(property, isSecretKey(name)),
              ]),
            ),
          ];
        }
        return [key, walk(child, secret)];
      }),
    );
  };
  return walk(schema, false);
}

/**
 * The model-visible listing: each tool's address, whether it writes, what it does, and its
 * input schema as JSON, so the model sees which arguments are required before it calls one.
 * Credentials in the description or in schema values are redacted first.
 */
export function formatPluginTools(tools: readonly QDashApi.PluginAgentToolInfo[]): string {
  if (tools.length === 0) return "No enabled QDash plugin contributes an agent tool.";
  return [
    `${tools.length} QDash plugin agent tool(s). Call one with qdash_invoke_plugin_tool and arguments matching its input schema:`,
    ...tools.map((tool) =>
      [
        "",
        `## ${tool.plugin_id}/${tool.name} (${tool.read_only ? "read-only" : "writes; needs approval"})`,
        ...(tool.description ? [redactCredentialText(tool.description)] : []),
        "Input schema:",
        "```json",
        JSON.stringify(redactSchemaCredentials(tool.input_schema), null, 2),
        "```",
      ].join("\n"),
    ),
  ].join("\n");
}

function findTool(
  tools: readonly QDashApi.PluginAgentToolInfo[],
  pluginId: string,
  toolName: string,
): QDashApi.PluginAgentToolInfo | undefined {
  return tools.find((tool) => tool.plugin_id === pluginId && tool.name === toolName);
}

export function registerPluginTools(pi: Pick<ExtensionAPI, "registerTool">, deps: PluginToolDependencies): void {
  pi.registerTool({
    name: "qdash_list_plugin_tools",
    label: "QDash Plugin Tools",
    description:
      "List the agent tools that installed QDash plugins contribute: plugin ID, tool name, description, JSON input schema, and whether the tool only reads. Read-only.",
    promptSnippet: "List the agent tools that QDash plugins add",
    promptGuidelines: [
      "Use qdash_list_plugin_tools to discover lab-specific tools that QDash plugins provide before calling qdash_invoke_plugin_tool.",
    ],
    parameters: Type.Object({ ...connectionParams }),
    async execute(_toolCallId, params: ConnectionParams) {
      const client = await deps.makeClient(params);
      const { tools } = await client.listPluginAgentTools();
      return toTextToolResult(formatPluginTools(tools), { tools }, { tool: "qdash_list_plugin_tools" });
    },
  });

  pi.registerTool({
    name: "qdash_invoke_plugin_tool",
    label: "QDash Invoke Plugin Tool",
    description:
      "Run an agent tool that a QDash plugin contributes, with a JSON object of arguments matching its input schema. A tool the plugin marks as writing needs the user's approval.",
    promptSnippet: "Run an agent tool that a QDash plugin adds",
    promptGuidelines: [
      "Call qdash_list_plugin_tools first and pass arguments that match the tool's input_schema to qdash_invoke_plugin_tool.",
      "Only call a plugin tool that is not read-only after the user asked for the change it makes.",
    ],
    parameters: Type.Object({
      ...connectionParams,
      pluginId: Type.String({ description: "Plugin ID from qdash_list_plugin_tools, such as my-lab." }),
      toolName: Type.String({ description: "Tool name from qdash_list_plugin_tools, such as lookup-fridge." }),
      arguments: Type.Optional(
        Type.Record(Type.String(), Type.Unknown(), {
          description: "JSON object of arguments matching the tool's input_schema. Defaults to {}.",
        }),
      ),
    }),
    async execute(toolCallId, params: InvokePluginToolParams, signal, _onUpdate, ctx) {
      const client = await deps.makeClient(params);
      const { tools } = await client.listPluginAgentTools();
      const tool = findTool(tools, params.pluginId, params.toolName);
      if (tool === undefined) {
        throw new Error(
          `No enabled QDash plugin tool ${params.pluginId}/${params.toolName}; call qdash_list_plugin_tools to see the available tools.`,
        );
      }
      if (!tool.read_only) {
        await requireWriteApproval(
          "qdash_invoke_plugin_tool",
          toolCallId,
          params,
          ctx as WriteApprovalContext | undefined,
          {
            title: `Run QDash plugin tool ${tool.plugin_id}/${tool.name}?`,
            message: `The plugin marks ${tool.plugin_id}/${tool.name} as a tool that changes state.`,
          },
        );
      }
      throwIfWriteCancelled(signal, "qdash_invoke_plugin_tool");
      // Without approval, QDash must refuse the call if the instance it builds turns out to write.
      const response = await client.invokePluginAgentTool(tool.plugin_id, tool.name, params.arguments ?? {}, {
        requireReadOnly: tool.read_only,
      });
      return toToolResult(response.result, {
        tool: "qdash_invoke_plugin_tool",
        pluginId: tool.plugin_id,
        toolName: tool.name,
        readOnly: tool.read_only,
      });
    },
  });
}
