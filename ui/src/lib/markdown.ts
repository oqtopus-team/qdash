import type {
  BlockParseContext,
  CodeBlockNode,
  InlineNode,
  MarkdownExtension,
  UrlTransform,
} from "@tanstack/markdown";
import { autolinksExtension } from "@tanstack/markdown/extensions/autolinks";
import type { MarkdownReactOptions } from "@tanstack/markdown/react";

const SCHEME_RE = /^([a-z][a-z0-9+.-]*):/i;
const SAFE_SCHEMES = new Set(["http", "https", "mailto", "tel"]);
const SAFE_DATA_IMAGE_RE = /^data:image\/(png|jpe?g|gif|webp);base64,/i;

// Control characters, plus Unicode format characters (\p{Cf}) such as zero-width
// spaces and joiners, bidi controls, the BOM and soft hyphens. Models sometimes
// emit them inside link destinations, where a leading U+200C turns the
// root-relative `/task-results/...` into a relative path.
const INVISIBLE_URL_CHARS_RE = /[\p{Cc}\p{Cf}]/gu;
const PERCENT_RUN_RE = /(?:%[0-9A-Fa-f]{2})+/g;
const FORMAT_CHAR_RE = /^\p{Cf}$/u;

/** The byte length of the UTF-8 sequence a lead byte starts, or 0 for a stray byte. */
function utf8Length(lead: number): number {
  if (lead < 0x80) return 1;
  if (lead >= 0xc2 && lead < 0xe0) return 2;
  if (lead >= 0xe0 && lead < 0xf0) return 3;
  if (lead >= 0xf0 && lead < 0xf5) return 4;
  return 0;
}

/** Drop the percent-encoded format characters from a run of `%XX` escapes, keeping the rest as written. */
function withoutEncodedFormatChars(run: string): string {
  let result = "";
  for (let at = 0; at < run.length;) {
    const length = utf8Length(Number.parseInt(run.slice(at + 1, at + 3), 16)) || 1;
    const escape = run.slice(at, at + length * 3);
    let char: string | null = null;
    try {
      char = decodeURIComponent(escape);
    } catch {
      // Not valid UTF-8: keep the escape as written.
    }
    if (char === null || !FORMAT_CHAR_RE.test(char)) result += escape;
    at += escape.length;
  }
  return result;
}

/**
 * Remove control and invisible format characters from a URL, both raw and
 * percent-encoded (`%E2%80%8C`), so neither can hide a scheme or break a path.
 * Other escapes, such as encoded non-ASCII text, are kept as written.
 */
export function stripInvisibleUrlChars(url: string): string {
  return url.replace(INVISIBLE_URL_CHARS_RE, "").replace(PERCENT_RUN_RE, withoutEncodedFormatChars);
}

/**
 * Allows relative URLs and the http, https, mailto and tel schemes, plus
 * inline raster base64 images, which the task-knowledge API returns.
 * Control and invisible format characters, raw or percent-encoded, are removed
 * first, so they can neither hide a scheme (`java\u200cscript:`,
 * `java%E2%80%8Cscript:`) nor break an internal path.
 *
 * The scheme is read with all whitespace removed, which conservatively blocks
 * a split `java script:` as well (browsers drop tabs and newlines in URLs). Unlike the renderer's default, an
 * accepted URL keeps its inner spaces: `![plot](<./my plot.png>)` must load
 * `./my plot.png`. A rejected URL returns null, which renders a link as text
 * and an image as its alt text.
 */
export const safeUrlTransform = ((url, kind) => {
  const cleaned = stripInvisibleUrlChars(url).trim();
  const compact = cleaned.replace(/\s+/g, "");
  if (kind === "image" && SAFE_DATA_IMAGE_RE.test(compact)) return compact;
  const scheme = SCHEME_RE.exec(compact)?.[1].toLowerCase();
  if (scheme !== undefined && !SAFE_SCHEMES.has(scheme)) return null;
  if (kind === "image" && cleaned === "") return null;
  return cleaned;
}) satisfies UrlTransform;

const INDENTED_CODE_RE = /^(?: {4}| {0,3}\t)/;

function isBlank(line: string): boolean {
  return line.trim() === "";
}

/** An ATX heading, a thematic break, or a closing code fence. */
const CLOSED_BLOCK_LINE_RE =
  /^ {0,3}(?:#{1,6}(?:[ \t]|$)|([-*_])(?:[ \t]*\1){2,}[ \t]*$|(?:`{3,}|~{3,})[ \t]*$)/;

/**
 * Whether an indented line at `index` can open a code block. It can at the
 * start of a container, after a blank line, or right after a single-line block
 * that has already ended.
 *
 * Paragraph continuation lines never reach a block extension, but the parser
 * ends a paragraph early at a list marker indented up to 8 spaces. Without this
 * check, `para` followed by `    - item` would turn into code.
 */
function canOpenIndentedCode(lines: string[], index: number): boolean {
  if (index === 0) return true;
  const previous = lines[index - 1];
  return isBlank(previous) || CLOSED_BLOCK_LINE_RE.test(previous);
}

/**
 * CommonMark indented code blocks, which the TanStack parser leaves out.
 * List item content arrives here with the item's own indent already removed,
 * so nested lists keep parsing as lists.
 */
function parseIndentedCode({
  lines,
  index,
  consume,
}: BlockParseContext): CodeBlockNode | undefined {
  if (!INDENTED_CODE_RE.test(lines[index])) return undefined;
  if (!canOpenIndentedCode(lines, index)) return undefined;

  let end = index;
  let last = index;
  while (end < lines.length) {
    if (INDENTED_CODE_RE.test(lines[end])) last = end;
    else if (!isBlank(lines[end])) break;
    end++;
  }
  const value = lines
    .slice(index, last + 1)
    .map((line) => line.replace(INDENTED_CODE_RE, ""))
    .join("\n");
  consume(last + 1 - index);
  return { type: "code", value };
}

const indentedCodeExtension: MarkdownExtension = {
  name: "indented-code",
  parseBlock: parseIndentedCode,
};

const DOMAIN = "[A-Za-z0-9_-]+(?:\\.[A-Za-z0-9_-]+)+";
const AUTOLINK_RE = new RegExp(
  [
    `<([A-Za-z0-9.!#$%&'*+/=?^_{|}~-]+@${DOMAIN})>`,
    `(?<![\\p{L}\\p{N}_/@.+-])(www\\.[^\\s<]+)`,
    `(?<![\\p{L}\\p{N}_/@.+-])([A-Za-z0-9._+-]+@${DOMAIN})`,
  ].join("|"),
  "gu",
);
const WWW_RE = /^www\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*/;

const TRAILING_PUNCTUATION = new Set("?!.,:;*_~'\"");

/**
 * GFM drops trailing punctuation and unbalanced closing parentheses. The
 * parentheses are counted once so a long run of `)` trims in linear time.
 */
function trimWww(candidate: string): string {
  let open = 0;
  let close = 0;
  for (const char of candidate) {
    if (char === "(") open++;
    else if (char === ")") close++;
  }
  let end = candidate.length;
  while (end > 0) {
    const char = candidate[end - 1];
    if (TRAILING_PUNCTUATION.has(char)) end--;
    else if (char === ")" && close > open) {
      close--;
      end--;
    } else break;
  }
  return candidate.slice(0, end);
}

function link(href: string, label: string): InlineNode {
  return { type: "link", href, children: [{ type: "text", value: label }] };
}

function linkifyText(value: string): InlineNode[] {
  const nodes: InlineNode[] = [];
  let last = 0;
  for (const match of value.matchAll(AUTOLINK_RE)) {
    const [whole, angleEmail, www, email] = match;
    let node: InlineNode | null = null;
    let length = whole.length;
    if (angleEmail !== undefined) {
      node = link(`mailto:${angleEmail}`, angleEmail);
    } else if (www !== undefined) {
      const url = trimWww(www);
      length = url.length;
      if (WWW_RE.test(url)) node = link(`http://${url}`, url);
    } else if (!/[-_]$/.test(email)) {
      node = link(`mailto:${email}`, email);
    }
    if (node === null) continue;
    if (match.index > last) nodes.push({ type: "text", value: value.slice(last, match.index) });
    nodes.push(node);
    last = match.index + length;
  }
  if (last === 0) return [{ type: "text", value }];
  if (last < value.length) nodes.push({ type: "text", value: value.slice(last) });
  return nodes;
}

function linkifyNodes(nodes: InlineNode[]): InlineNode[] {
  return nodes.flatMap((node): InlineNode[] => {
    switch (node.type) {
      case "text":
        return linkifyText(node.value);
      case "strong":
      case "emphasis":
      case "strike":
        return [{ ...node, children: linkifyNodes(node.children) }];
      default:
        // Links, code spans, images and raw HTML keep their text untouched.
        return [node];
    }
  });
}

/**
 * GFM's `www.` and email autolinks; the TanStack autolinks extension covers
 * only `http(s)://` URLs.
 */
const gfmAutolinksExtension: MarkdownExtension = {
  name: "gfm-autolinks",
  transformInline: linkifyNodes,
};

/**
 * Parser and renderer options shared by every user-content Markdown view.
 * Frontmatter is off because notes may open with a `---` rule; parsing it as
 * YAML would hide the first lines.
 */
export const markdownOptions = {
  frontmatter: false,
  urlTransform: safeUrlTransform,
  extensions: [indentedCodeExtension, autolinksExtension(), gfmAutolinksExtension],
} satisfies MarkdownReactOptions;

/**
 * The GitHub-style anchor of a heading: lowercase, punctuation dropped, spaces as hyphens, so
 * `/knowledge/<TaskName>#failure-modes` reaches the "Failure Modes" section of a task.md.
 * Letters and digits of any script are kept, as GitHub keeps them.
 */
export function headingSlug(text: string): string {
  return text
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s_-]/gu, "")
    .replace(/\s/g, "-");
}

/**
 * Unique heading anchors in document order, as GitHub assigns them: a repeated heading gets
 * `-1`, `-2`, ..., skipping a suffix a heading's own text already claimed ("Failure Modes 1").
 * A heading without letters or digits is anchored as `section`.
 */
export function createHeadingSlugger(): (text: string) => string {
  const occurrences = new Map<string, number>();
  return (text) => {
    const base = headingSlug(text) || "section";
    let slug = base;
    while (occurrences.has(slug)) {
      const count = (occurrences.get(base) ?? 0) + 1;
      occurrences.set(base, count);
      slug = `${base}-${count}`;
    }
    occurrences.set(slug, 0);
    return slug;
  };
}
