import assert from "node:assert/strict";
import { test } from "node:test";

import { formatPluginTools, registerPluginTools } from "../.test-dist/tools/plugin-tools.js";

const TOOLS = [
  {
    plugin_id: "my-lab",
    name: "lookup-fridge",
    description: "Fridge temperature.",
    input_schema: { type: "object", properties: { fridge: { type: "string" } }, required: ["fridge"] },
    read_only: true,
  },
  { plugin_id: "my-lab", name: "park-qubit", description: "", input_schema: { type: "object" }, read_only: false },
];

function registered(client) {
  const tools = new Map();
  registerPluginTools(
    {
      registerTool(tool) {
        tools.set(tool.name, tool);
      },
    },
    {
      async makeClient() {
        return client;
      },
    },
  );
  return tools;
}

function fakeClient(calls = []) {
  return {
    async listPluginAgentTools() {
      calls.push(["list"]);
      return { tools: TOOLS };
    },
    async invokePluginAgentTool(pluginId, toolName, args) {
      calls.push(["invoke", pluginId, toolName, args]);
      return { plugin_id: pluginId, tool_name: toolName, result: { kelvin: 0.01, args } };
    },
  };
}

test("the list tool shows each plugin tool with its address and write flag", async () => {
  const tool = registered(fakeClient()).get("qdash_list_plugin_tools");
  const result = await tool.execute("t", {});
  const text = result.content[0].text;
  assert.match(text, /## my-lab\/lookup-fridge \(read-only\)\nFridge temperature\./);
  assert.match(text, /## my-lab\/park-qubit \(writes; needs approval\)/);
  // The schema is in the model-visible content, not only in the details.
  const schema = JSON.stringify(TOOLS[0].input_schema, null, 2);
  assert.ok(text.includes(`Input schema:\n\`\`\`json\n${schema}\n\`\`\``), text);
  assert.match(result.content[0].text, /"required": \[\n\s+"fridge"\n\s+\]/);
  assert.deepEqual(result.details.data.tools, TOOLS);
});

test("an empty listing says so", () => {
  assert.equal(formatPluginTools([]), "No enabled QDash plugin contributes an agent tool.");
});

test("a read-only plugin tool runs without approval", async () => {
  const calls = [];
  const tool = registered(fakeClient(calls)).get("qdash_invoke_plugin_tool");
  const result = await tool.execute(
    "t",
    { pluginId: "my-lab", toolName: "lookup-fridge", arguments: { fridge: "F1" } },
    undefined,
    undefined,
    {},
  );
  assert.deepEqual(calls, [["list"], ["invoke", "my-lab", "lookup-fridge", { fridge: "F1" }]]);
  assert.deepEqual(result.details.data, { kelvin: 0.01, args: { fridge: "F1" } });
  assert.equal(result.details.readOnly, true);
});

test("a writing plugin tool is refused without the user's approval", async () => {
  const calls = [];
  const tool = registered(fakeClient(calls)).get("qdash_invoke_plugin_tool");
  await assert.rejects(
    tool.execute("t", { pluginId: "my-lab", toolName: "park-qubit" }, undefined, undefined, { hasUI: false }),
    /approval|confirm/i,
  );
  assert.deepEqual(calls, [["list"]]);
});

test("a tool the listing does not show is refused before it runs", async () => {
  const calls = [];
  const tool = registered(fakeClient(calls)).get("qdash_invoke_plugin_tool");
  await assert.rejects(
    tool.execute("t", { pluginId: "my-lab", toolName: "nope" }, undefined, undefined, {}),
    /qdash_list_plugin_tools/,
  );
  assert.deepEqual(calls, [["list"]]);
});
