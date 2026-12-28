/**
 * Where an MCP client starts among the offered tools: pi-qdash's request-type routing guide
 * (`intentRoutingGuide`), limited to the tools this server offers. It is part of the server's
 * `initialize` instructions and is also served as the `qdash://guide/tool-routing` resource.
 */
import type { Resource } from "@modelcontextprotocol/sdk/types.js";
import { intentRoutingGuide } from "@oqtopus-team/pi-qdash/extensions/lib/guidance/tool-intents.ts";

import type { SkillResources } from "./resources.ts";

export const TOOL_ROUTING_GUIDE_URI = "qdash://guide/tool-routing";
const MARKDOWN = "text/markdown";

/** The routing guide for `toolNames`, or null when no request type has an offered tool. */
export function toolRoutingGuide(toolNames: Iterable<string>): string | null {
  // Every offered tool is listed up front: nothing is deferred, so nothing is marked.
  return intentRoutingGuide(toolNames);
}

/** `skills` with the routing guide for `toolNames` listed first, when there is one. */
export function withToolRoutingGuide(
  skills: SkillResources,
  toolNames: Iterable<string>,
): SkillResources {
  const guide = toolRoutingGuide(toolNames);
  if (!guide) return skills;
  const text = `# QDash tool routing\n\n${guide}\n`;
  const resource: Resource = {
    uri: TOOL_ROUTING_GUIDE_URI,
    name: "tool-routing",
    title: "QDash tool routing guide",
    description: "Which offered QDash tools to start with for each request type.",
    mimeType: MARKDOWN,
  };
  return {
    resources: [resource, ...skills.resources],
    skills: skills.skills,
    read(uri) {
      if (uri === TOOL_ROUTING_GUIDE_URI) {
        return { contents: [{ uri, mimeType: MARKDOWN, text }] };
      }
      return skills.read(uri);
    },
  };
}
