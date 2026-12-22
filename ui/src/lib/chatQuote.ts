/**
 * Quote-replies: part of an answer, as a Markdown blockquote at the top of the next message.
 */

/** Longer quotes are cut here, so a long answer does not flood the composer. */
export const MAX_QUOTE_CHARS = 1_200;

/** The text, trimmed and bounded, as a Markdown blockquote; "" for blank text. */
export function quoteMarkdown(text: string, maxChars: number = MAX_QUOTE_CHARS): string {
  let body = text.replace(/\r\n?/g, "\n").trim();
  if (!body) return "";
  if (body.length > maxChars) body = `${body.slice(0, maxChars).trimEnd()}…`;
  // Collapse runs of blank lines so the quote stays one block.
  body = body.replace(/\n{3,}/g, "\n\n");
  return body
    .split("\n")
    .map((line) => (line.trim() ? `> ${line}` : ">"))
    .join("\n");
}

/**
 * The draft with a quote added: on its own after any text already there, with a blank
 * line after it so the reply starts as a new paragraph.
 */
export function withQuote(draft: string, quote: string): string {
  if (!quote) return draft;
  const before = draft.trimEnd();
  return `${before ? `${before}\n\n` : ""}${quote}\n\n`;
}

/** The text the user has selected inside `container`, or "" when the selection lies elsewhere. */
export function selectedTextWithin(container: Node | null): string {
  if (!container || typeof window === "undefined") return "";
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed || selection.rangeCount === 0) return "";
  const range = selection.getRangeAt(0);
  if (!container.contains(range.commonAncestorContainer)) return "";
  return selection.toString();
}
