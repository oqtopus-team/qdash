// @vitest-environment happy-dom
import { readdirSync, readFileSync } from "node:fs";
import { join, relative, resolve } from "node:path";

import { beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { renderMermaid, resetMermaidCache } from "@/lib/chatMermaid";

type Call = { kind: "initialize"; config: Record<string, unknown> } | { kind: "render" };

const mermaid = vi.hoisted(() => ({
  calls: [] as Call[],
  rendering: 0,
  overlapped: false,
  initialize: vi.fn(),
  render: vi.fn(),
}));
vi.mock("mermaid", () => ({ default: mermaid }));

const beautiful = vi.hoisted(() => ({ renderMermaidSVG: vi.fn() }));
vi.mock("beautiful-mermaid", async (importOriginal) => {
  const actual = await importOriginal<typeof import("beautiful-mermaid")>();
  beautiful.renderMermaidSVG.mockImplementation(actual.renderMermaidSVG);
  return { ...actual, renderMermaidSVG: beautiful.renderMermaidSVG };
});

// Diagram types only Mermaid draws, so these renders exercise the Mermaid queue.
const PIE_A = 'pie\n  "A": 1';
const PIE_B = 'pie\n  "B": 1';
const PIE_C = 'pie\n  "C": 1';
const PIE_D = 'pie\n  "D": 1';

const SRC_DIR = resolve(__dirname, "../..");
const SKIPPED_DIRS = new Set(["client", "schemas", "node_modules", "__tests__"]);

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    if (entry.isDirectory()) {
      return SKIPPED_DIRS.has(entry.name) ? [] : sourceFiles(join(dir, entry.name));
    }
    return /\.tsx?$/.test(entry.name) ? [join(dir, entry.name)] : [];
  });
}

beforeEach(() => {
  resetMermaidCache();
  beautiful.renderMermaidSVG.mockClear();
  mermaid.calls = [];
  mermaid.rendering = 0;
  mermaid.overlapped = false;
  mermaid.initialize.mockReset();
  mermaid.initialize.mockImplementation((config: Record<string, unknown>) => {
    mermaid.calls.push({ kind: "initialize", config });
  });
  mermaid.render.mockReset();
  mermaid.render.mockImplementation(async (_id: string, source: string) => {
    mermaid.calls.push({ kind: "render" });
    if (mermaid.rendering > 0) mermaid.overlapped = true;
    mermaid.rendering += 1;
    // Yield so a concurrent caller would get a chance to interleave.
    await new Promise((resolve) => setTimeout(resolve, 5));
    mermaid.rendering -= 1;
    return {
      svg: `<svg><a href="https://example.com" onclick="alert(1)"><text>${source}</text></a></svg>`,
    };
  });
});

describe("renderMermaid", () => {
  it("serializes interleaved chat and non-chat renders, each under its own strict config", async () => {
    const results = await Promise.all([
      renderMermaid(PIE_A, "default", { links: "keep" }),
      renderMermaid(PIE_B, "neutral"),
      renderMermaid(PIE_C, "default", { links: "keep" }),
      renderMermaid(PIE_D, "dark"),
    ]);

    expect(mermaid.overlapped).toBe(false);
    // Every render is directly preceded by the initialize for that render's theme.
    expect(
      mermaid.calls.map((call) => (call.kind === "render" ? "render" : call.config.theme)),
    ).toEqual(["default", "render", "neutral", "render", "default", "render", "dark", "render"]);
    for (const call of mermaid.calls) {
      if (call.kind !== "initialize") continue;
      expect(call.config).toMatchObject({
        securityLevel: "strict",
        startOnLoad: false,
        suppressErrorRendering: true,
      });
    }
    expect(results.every((result) => result.status === "ok")).toBe(true);
  });

  it("initializes before every render, even when the config has not changed", async () => {
    await renderMermaid(PIE_A, "neutral");
    await renderMermaid(PIE_B, "neutral");
    expect(mermaid.initialize).toHaveBeenCalledTimes(2);
    expect(mermaid.render).toHaveBeenCalledTimes(2);
  });

  it("strips link targets for chat and keeps them elsewhere, removing handlers in both", async () => {
    const chat = await renderMermaid(PIE_A, "neutral");
    const other = await renderMermaid(PIE_A, "default", {
      links: "keep",
    });
    if (chat.status !== "ok" || other.status !== "ok") throw new Error("render failed");

    expect(chat.svg).not.toContain("href");
    expect(other.svg).toContain('href="https://example.com"');
    expect(chat.svg).not.toContain("onclick");
    expect(other.svg).not.toContain("onclick");
  });

  it("caches chat and non-chat results separately", async () => {
    await renderMermaid(PIE_A, "default");
    await renderMermaid(PIE_A, "default", { links: "keep" });
    await renderMermaid(PIE_A, "default", { links: "keep" });
    expect(mermaid.render).toHaveBeenCalledTimes(2);
  });

  it("reports a failed render and keeps the queue going", async () => {
    mermaid.render.mockRejectedValueOnce(new Error("Parse error on line 2"));
    const [failed, next] = await Promise.all([
      renderMermaid('pie\n  "A"', "default", { links: "keep" }),
      renderMermaid(PIE_B, "neutral"),
    ]);
    expect(failed).toEqual({
      status: "error",
      message: "Parse error on line 2",
    });
    expect(next.status).toBe("ok");
  });

  it("is the only module that loads a Mermaid renderer", () => {
    const loaders = sourceFiles(SRC_DIR)
      .filter((file) =>
        /(from|import\()\s*["'](beautiful-)?mermaid["']/.test(readFileSync(file, "utf8")),
      )
      .map((file) => relative(SRC_DIR, file));
    expect(loaders).toEqual(["lib/chatMermaid.ts"]);
  });
});

describe("renderMermaid fast path", () => {
  it("draws supported diagrams with beautiful-mermaid without loading Mermaid", async () => {
    const sources = [
      "graph TD\n A --> B",
      "flowchart LR\n A --> B",
      "stateDiagram-v2\n [*] --> A",
      "sequenceDiagram\n A->>B: hi",
      "classDiagram\n A <|-- B",
      "erDiagram\n A ||--o{ B : has",
      "xychart-beta\n x-axis [a, b]\n bar [1, 2]",
    ];
    const rendered = await Promise.all(sources.map((source) => renderMermaid(source, "neutral")));

    expect(rendered.map((result) => result.status)).toEqual(sources.map(() => "ok"));
    expect(beautiful.renderMermaidSVG).toHaveBeenCalledTimes(sources.length);
    expect(mermaid.initialize).not.toHaveBeenCalled();
    expect(mermaid.render).not.toHaveBeenCalled();
  });

  it("returns a scoped SVG themed by DaisyUI variables", async () => {
    const result = await renderMermaid("graph TD\n A --> B", "neutral");
    if (result.status !== "ok") throw new Error("render failed");

    const svg = new DOMParser()
      .parseFromString(`<body>${result.svg}</body>`, "text/html")
      .querySelector("svg");
    expect(svg?.getAttribute("id")).toMatch(/^qdash-mermaid-\d+$/);
    expect(svg?.getAttribute("width")).toBe("100%");
    expect(svg?.getAttribute("viewBox")).toMatch(/^0 0 [\d.]+ [\d.]+$/);
    expect(svg?.getAttribute("style")).toContain("--bg:var(--color-base-100)");
    expect(svg?.getAttribute("style")).toContain("--fg:var(--color-base-content)");
  });

  it("neutralizes fast-path output like Mermaid output", async () => {
    beautiful.renderMermaidSVG.mockReturnValueOnce(
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10" width="10" height="10"><script>alert(1)</script><a href="javascript:alert(1)" onclick="alert(1)"><text onmouseover="alert(1)">A</text></a></svg>',
    );
    const result = await renderMermaid("graph TD\n A --> B", "neutral");
    if (result.status !== "ok") throw new Error("render failed");
    expect(result.svg).not.toContain("<script");
    expect(result.svg).not.toContain("onclick");
    expect(result.svg).not.toContain("onmouseover");
    expect(result.svg).not.toContain("href");
  });

  it("falls back to Mermaid under the locked config when beautiful-mermaid throws", async () => {
    beautiful.renderMermaidSVG.mockImplementationOnce(() => {
      throw new Error("unsupported");
    });
    const result = await renderMermaid("graph TD\n A --> B", "dark");

    expect(result.status).toBe("ok");
    expect(mermaid.initialize).toHaveBeenCalledWith(
      expect.objectContaining({
        theme: "dark",
        securityLevel: "strict",
        startOnLoad: false,
        suppressErrorRendering: true,
      }),
    );
    expect(mermaid.render).toHaveBeenCalledTimes(1);
  });

  it("sends unsupported types, directives, and click bindings to Mermaid", async () => {
    const sources = [
      'pie\n  "A": 1',
      "gantt\n  title Plan",
      '%%{init: {"securityLevel": "loose"}}%%\ngraph TD\n  A-->B',
      'graph TD\n  A-->B\n  click A href "https://example.com"',
      'graph TD\n  A-->B; click A href "https://example.com"',
      "flowchart TD\n  A@{ shape: rect }",
    ];
    for (const source of sources) await renderMermaid(source, "neutral");

    expect(beautiful.renderMermaidSVG).not.toHaveBeenCalled();
    expect(mermaid.render).toHaveBeenCalledTimes(sources.length);
  });

  it.each([
    ["compact link", "graph TD\n  A-->B"],
    ["compact link in a one-line flowchart", "graph TD; A-->B"],
    ["compact labeled link", "flowchart LR\n  A-->|go|B"],
    ["compact dotted link", "graph TD\n  A-.->B"],
    ["compact link with text", "graph TD\n  A-- go -->B"],
    ["circle end", "graph TD\n  A --o B"],
    ["cross end", "graph TD\n  A --x B"],
    ["circle on both ends", "graph TD\n  A o--o B"],
    ["cross on both ends", "graph TD\n  A x--x B"],
    ["thick circle end", "graph TD\n  A ==o B"],
    ["long circle end", "graph TD\n  A ---o B"],
    ["dotted cross end", "graph TD\n  A -.-x B"],
    ["invisible link", "graph TD\n  A ~~~ B"],
    ["compact link between Unicode ids", "graph TD\n  あ-->い"],
    ["compact link between accented ids", "graph TD\n  é-->ü"],
    ["spaced link between Unicode ids", "graph TD\n  あ --> い"],
    ["link to a Unicode id", "graph TD\n  A --> い"],
    ["Unicode id joined with &", "graph TD\n  A --> B & い"],
    ["Unicode id after a subgraph on one line", "graph TD\n  subgraph X; あ --> い; end"],
    ["link after a Unicode subgraph on one line", "graph TD\n  subgraph 校正; A --> B; end"],
    ["second statement on one line", "graph TD\n  A --> B; B --> C"],
  ])("sends a flowchart %s, which the fast renderer drops, to Mermaid", async (_kind, source) => {
    const result = await renderMermaid(source, "neutral");

    expect(result.status).toBe("ok");
    expect(beautiful.renderMermaidSVG).not.toHaveBeenCalled();
    expect(mermaid.render).toHaveBeenCalledWith(expect.any(String), source);
  });

  it.each([
    ["spaced link", "graph TD\n  A --> B"],
    ["link between shaped nodes", "graph LR\n  A[Start]-->B(End)"],
    ["labeled link", "graph TD\n  A -->|go| B"],
    ["link with text", "graph TD\n  A -- go --> B"],
    ["link between Unicode labels", "graph TD\n  A[開始] --> B(終了)"],
    ["link with Unicode text", "graph TD\n  A -- 次へ --> B"],
    ["link with a Unicode label", "graph TD\n  A -->|次へ| B"],
    ["link inside a Unicode subgraph", "graph TD\n  subgraph 校正\n  A --> B\n  end"],
    ["link with a trailing semicolon", "graph TD\n  A --> B;"],
    ["link between labels containing ;", 'graph TD\n  A["開始; 準備"] --> B'],
  ])(
    "draws a flowchart %s with the fast renderer, keeping both nodes and the edge",
    async (_kind, source) => {
      const result = await renderMermaid(source, "neutral");
      expect(result.status).toBe("ok");

      // happy-dom drops SVG content after a <style> when neutralizing, so check the renderer output.
      const svg = String(beautiful.renderMermaidSVG.mock.results[0]?.value);
      expect(svg).toMatch(/class="node" data-id="A"/);
      expect(svg).toMatch(/class="node" data-id="B"/);
      expect(svg).toMatch(/class="edge" data-from="A" data-to="B"/);
      expect(mermaid.render).not.toHaveBeenCalled();
    },
  );

  it("keeps compact links in other diagram types on the fast renderer", async () => {
    const result = await renderMermaid("stateDiagram-v2\n  s1-->s2", "neutral");

    expect(result.status).toBe("ok");
    expect(beautiful.renderMermaidSVG).toHaveBeenCalledTimes(1);
    expect(mermaid.render).not.toHaveBeenCalled();
  });

  it("still strips click link targets from chat diagrams", async () => {
    const result = await renderMermaid(
      'graph TD\n  A-->B\n  click A href "https://example.com"',
      "neutral",
    );
    if (result.status !== "ok") throw new Error("render failed");
    expect(result.svg).not.toContain('href="');
  });

  it("renders identical fast-path diagrams once, whether cached or in flight", async () => {
    const [first, second] = await Promise.all([
      renderMermaid("graph TD\n A --> B", "neutral"),
      renderMermaid("graph TD\n A --> B", "neutral"),
    ]);
    const third = await renderMermaid("graph TD\n A --> B", "neutral");

    expect(beautiful.renderMermaidSVG).toHaveBeenCalledTimes(1);
    expect(second).toBe(first);
    expect(third).toBe(first);
  });
});
