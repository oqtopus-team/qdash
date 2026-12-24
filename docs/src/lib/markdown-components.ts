/**
 * How the generated Markdown (`.md` pages, llms.txt) writes components that
 * Nimbus does not convert itself. Without these, a component keeps only its
 * children, so a Collapsible's title and a Badge's text would be lost.
 * Change `revision` when the output changes.
 */
import type { GeneratedMarkdownComponentTransform } from "@cloudflare/nimbus-docs/types";

const text = (value: string | boolean | undefined): string =>
  typeof value === "string" ? value : "";

export const markdownComponents: Record<string, GeneratedMarkdownComponentTransform> = {
  Collapsible: {
    revision: "1",
    render: ({ attrs, children }) => `**${text(attrs.title)}**\n\n${children.trim()}\n`,
  },
  Badge: {
    revision: "1",
    render: ({ attrs, children }) => `**${text(attrs.text) || children.trim()}**`,
  },
};
