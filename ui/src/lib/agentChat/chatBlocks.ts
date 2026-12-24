import type { AgentBlocksResult, ContentBlock } from "@/types/agentChat";

/** The blocks of an assistant answer, or `null` for a plain-text message. */
export function parseBlocksContent(content: string): AgentBlocksResult | null {
  if (!content.startsWith("{")) return null;
  try {
    const data = JSON.parse(content);
    if (data.blocks && Array.isArray(data.blocks)) {
      return data as AgentBlocksResult;
    }
  } catch {
    // Not JSON
  }
  return null;
}

/** The stored `render_ui` payload of a `ui` block; an old block without one keeps its text. */
export function uiPayload(block: ContentBlock): unknown {
  return block.ui ?? { fallback: block.content ?? "" };
}

/** The `render_ui` payload of an answer's block, or `null` when that block is not a composed UI. */
export function uiBlockAt(content: string, blockIndex: number): unknown {
  const block = parseBlocksContent(content)?.blocks[blockIndex];
  return block?.type === "ui" ? uiPayload(block) : null;
}
