/**
 * Turns ```mermaid fences into the `<pre class="mermaid">` blocks that
 * src/scripts/mermaid.ts renders, so pages keep plain Markdown fences.
 */
import type { MdastPluginDefinition } from "satteri";

const escapeHtml = (value: string): string =>
  value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

export const mermaidFences: MdastPluginDefinition = {
  name: "qdash-mermaid-fences",
  code(node, ctx) {
    if (node.lang !== "mermaid") return;
    ctx.replaceNode(node, {
      type: "html",
      value: `<pre class="mermaid">${escapeHtml(node.value)}</pre>`,
    });
  },
};
