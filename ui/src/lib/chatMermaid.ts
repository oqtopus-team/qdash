import type { MermaidConfig } from "mermaid";

import { scopeBeautifulSvg } from "@/lib/beautifulMermaidSvg";

/** `default` is the theme of non-chat Markdown; chat picks `dark` or `neutral`. */
export type MermaidTheme = "dark" | "neutral" | "default";

/**
 * What happens to links in a rendered diagram. Chat strips their targets so a
 * diagram cannot navigate away from the conversation; other Markdown keeps the
 * URLs that strict mode has already sanitized.
 */
type MermaidLinks = "strip" | "keep";

export interface MermaidRenderOptions {
  links?: MermaidLinks;
}

export type MermaidResult = { status: "ok"; svg: string } | { status: "error"; message: string };

/**
 * Settings no diagram can change, for every consumer on the page. `strict`
 * encodes HTML in labels and disables click callbacks; Mermaid also refuses these keys in `%%{init}%%`
 * directives, so a diagram cannot loosen them.
 */
const LOCKED_CONFIG: MermaidConfig = {
  startOnLoad: false,
  securityLevel: "strict",
  suppressErrorRendering: true,
};

const URL_ATTRIBUTES = ["href", "xlink:href", "target"];

/** Rendered diagrams kept for reuse across messages and re-renders. */
const CACHE_LIMIT = 200;

/**
 * Strips what could run code from a rendered diagram and, for `strip`, what
 * could navigate. Strict mode still turns `click A href "..."` into a link,
 * which would navigate away from the conversation, so stripped links keep
 * their label but lose their target.
 */
function neutralizeMermaidSvg(svg: string, links: MermaidLinks): string {
  if (typeof DOMParser === "undefined") return svg;
  const doc = new DOMParser().parseFromString(`<body>${svg}</body>`, "text/html");
  for (const script of Array.from(doc.querySelectorAll("script"))) script.remove();
  for (const element of Array.from(doc.body.querySelectorAll("*"))) {
    for (const attribute of Array.from(element.attributes)) {
      const name = attribute.name.toLowerCase();
      if (
        name.startsWith("on") ||
        (links === "strip" && element.localName === "a" && URL_ATTRIBUTES.includes(name))
      ) {
        element.removeAttribute(attribute.name);
      }
    }
  }
  return doc.body.innerHTML;
}

const results = new Map<string, MermaidResult>();
const inflight = new Map<string, Promise<MermaidResult>>();
let queue: Promise<unknown> = Promise.resolve();
let nextId = 0;

/**
 * Colors for the fast renderer. They are DaisyUI variables, so a rendered
 * diagram follows theme switches without rendering again.
 */
const BEAUTIFUL_OPTIONS = {
  bg: "var(--color-base-100)",
  fg: "var(--color-base-content)",
  transparent: true,
} as const;

/** Diagram types the fast renderer draws; Mermaid draws the rest. */
const BEAUTIFUL_HEADER =
  /^(?:graph|flowchart)\b|^stateDiagram(?:-v2)?\b|^(?:sequenceDiagram|classDiagram|erDiagram)\s*$|^xychart(?:-beta)?\b/;

/**
 * Syntax the fast renderer parses as nodes instead of honoring: `%%{init}%%`
 * directives, `click` bindings (also after `;`), and `@{ ... }` shape metadata. Mermaid draws
 * these, under the locked config.
 */
const MERMAID_ONLY_SYNTAX = /%%\{|(?:^|;)\s*click\s|@\{/m;

const FLOWCHART_HEADER = /^(?:graph|flowchart)\b/;

/**
 * Flowchart links the fast renderer drops without an error, losing the edge
 * and its target node: a bare node id written against its link (`A-->B`,
 * `A-.->B`), whose id swallows the dashes; circle and cross ends (`--o`,
 * `x--x`, `-.-x`); and invisible links (`~~~`). This also catches some
 * labels, such as `A[a--b]`, which Mermaid then draws.
 */
const MERMAID_ONLY_FLOWCHART_LINK =
  /[\p{L}\p{N}_](?:--|-\.)|(?:--|==|\.-)[ox]|[ox](?:--|==|-\.)|~~~/u;

/** Text the fast renderer draws as written: shape and edge labels, and subgraph titles. */
const FLOWCHART_LABEL =
  /"[^"]*"|\[[^\]]*\]|\([^)]*\)|\{[^}]*\}|\|[^|]*\||--[^->]*-->|==[^=>]*==>|-\.[^.]*\.->/g;

/**
 * Flowchart statements the fast renderer drops without an error, judged outside labels such as
 * `A[あ; い]`, which it draws as written: anything after a `;` that separates statements on one
 * line (a trailing `;` is fine), and non-ASCII node ids (`あ --> い` draws nothing). A
 * `subgraph` title may be non-ASCII.
 */
function hasUnsupportedStatement(line: string): boolean {
  const outsideLabels = line.replace(FLOWCHART_LABEL, " ");
  if (/;\s*\S/.test(outsideLabels)) return true;
  return !/^subgraph\b/.test(outsideLabels) && /[^\t\n\r -~]/.test(outsideLabels);
}

function prefersBeautiful(source: string): boolean {
  if (MERMAID_ONLY_SYNTAX.test(source)) return false;
  const lines = source.split("\n").map((line) => line.trim());
  const headerIndex = lines.findIndex((line) => line && !line.startsWith("%%"));
  if (headerIndex === -1) return false;
  const header = lines[headerIndex];
  if (!BEAUTIFUL_HEADER.test(header)) return false;
  if (!FLOWCHART_HEADER.test(header)) return true;
  // The header line counts too: `graph TD; A-->B` is one line.
  const body = lines.slice(headerIndex).filter((line) => !line.startsWith("%%"));
  return !body.some(
    (line) => MERMAID_ONLY_FLOWCHART_LINK.test(line) || hasUnsupportedStatement(line),
  );
}

let beautifulModule: Promise<typeof import("beautiful-mermaid")> | undefined;

function loadBeautiful(): Promise<typeof import("beautiful-mermaid")> {
  beautifulModule ??= import("beautiful-mermaid").catch((error: unknown) => {
    beautifulModule = undefined;
    throw error;
  });
  return beautifulModule;
}

/** Mermaid is a page-wide singleton: renders run one at a time, each under its own config. */
function renderWithMermaid(source: string, theme: MermaidTheme): Promise<string> {
  const task = queue.then(async () => {
    const mermaid = (await import("mermaid")).default;
    mermaid.initialize({ theme, ...LOCKED_CONFIG });
    const { svg } = await mermaid.render(`qdash-mermaid-${nextId++}`, source);
    return svg;
  });
  queue = task.catch(() => undefined);
  return task;
}

/**
 * Draws with beautiful-mermaid when it supports the diagram, and with Mermaid
 * otherwise or when it cannot parse the source, so Mermaid reports the error.
 */
async function renderSvg(source: string, theme: MermaidTheme): Promise<string> {
  if (prefersBeautiful(source)) {
    try {
      const { renderMermaidSVG } = await loadBeautiful();
      return scopeBeautifulSvg(
        renderMermaidSVG(source, BEAUTIFUL_OPTIONS),
        `qdash-mermaid-${nextId++}`,
      );
    } catch {
      // Unsupported syntax within a supported type: Mermaid handles it below.
    }
  }
  return renderWithMermaid(source, theme);
}

const cacheKey = (source: string, theme: MermaidTheme, links: MermaidLinks) =>
  `${theme}\0${links}\0${source}`;

/** A finished render of the diagram, or undefined when it has not run yet. */
export function getMermaidResult(
  source: string,
  theme: MermaidTheme,
  { links = "strip" }: MermaidRenderOptions = {},
): MermaidResult | undefined {
  return results.get(cacheKey(source, theme, links));
}

function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  return typeof error === "string" && error ? error : "Unknown error";
}

/**
 * Renders a diagram, loading a renderer on first use so pages without diagrams
 * never download one. This is the only place in the app that may call
 * `mermaid.initialize` or `mermaid.render`: Mermaid is a page-wide singleton
 * that keeps its config between the two calls, so its renders run one at a
 * time and each one initializes the strict config it needs, whichever
 * consumer rendered last. Output from either renderer is neutralized the same way.
 */
export function renderMermaid(
  source: string,
  theme: MermaidTheme,
  { links = "strip" }: MermaidRenderOptions = {},
): Promise<MermaidResult> {
  const key = cacheKey(source, theme, links);
  const done = results.get(key);
  if (done) return Promise.resolve(done);
  const running = inflight.get(key);
  if (running) return running;

  const task = renderSvg(source, theme)
    .then((svg): MermaidResult => ({ status: "ok", svg: neutralizeMermaidSvg(svg, links) }))
    .catch((error: unknown): MermaidResult => ({ status: "error", message: errorMessage(error) }))
    .then((result) => {
      inflight.delete(key);
      if (results.size >= CACHE_LIMIT) {
        const oldest = results.keys().next().value;
        if (oldest !== undefined) results.delete(oldest);
      }
      results.set(key, result);
      return result;
    });
  inflight.set(key, task);
  return task;
}

/** Forget rendered diagrams. For tests. */
export function resetMermaidCache(): void {
  results.clear();
  inflight.clear();
  queue = Promise.resolve();
}
