import { renderMermaidSVG } from "beautiful-mermaid";
import { describe, expect, it } from "vite-plus/test";

import { scopeBeautifulSvg } from "@/lib/beautifulMermaidSvg";

const OPTIONS = { bg: "var(--color-base-100)", fg: "var(--color-base-content)", transparent: true };

function styles(svg: string): string {
  return Array.from(svg.matchAll(/<style>([\s\S]*?)<\/style>/g), (match) => match[1]).join("");
}

function selectors(css: string): string[] {
  return Array.from(css.matchAll(/([^{}]+)\{/g), (match) => match[1].trim()).flatMap((list) =>
    list.split(",").map((selector) => selector.trim()),
  );
}

describe("scopeBeautifulSvg", () => {
  it.each([
    ["flowchart", "graph TD\n  A --> B"],
    ["class", "classDiagram\n  A <|-- B"],
    ["xychart", "xychart-beta\n  x-axis [a, b]\n  bar [1, 2]\n  line [2, 1]"],
  ])("confines %s styles and marker ids to the diagram", (_kind, source) => {
    const svg = scopeBeautifulSvg(renderMermaidSVG(source, OPTIONS), "d1");
    const css = styles(svg);

    expect(css).not.toContain("@import");
    expect(css).not.toContain("'Inter'");
    expect(selectors(css).length).toBeGreaterThan(0);
    for (const selector of selectors(css)) expect(selector).toMatch(/^#d1(\s|$)/);

    for (const [, id] of svg.matchAll(/\sid="([^"]+)"/g)) expect(id).toMatch(/^d1(-|$)/);
    for (const [, ref] of svg.matchAll(/url\(#([^)]+)\)/g)) expect(ref).toMatch(/^d1-/);
  });

  it("scopes marker references but leaves label text that looks like one", () => {
    const raw = renderMermaidSVG(
      'graph TD\n  A["see url(#foo) and url(#arrowhead)"] --> B',
      OPTIONS,
    );
    expect(raw).toContain('marker-end="url(#arrowhead)"');
    const svg = scopeBeautifulSvg(raw, "d1");

    expect(svg).toContain('marker-end="url(#d1-arrowhead)"');
    expect(svg).toMatch(/<text[^>]*>see url\(#foo\) and url\(#arrowhead\)<\/text>/);
    expect(svg).toContain('data-label="see url(#foo) and url(#arrowhead)"');
  });

  it("leaves references to ids the diagram does not define", () => {
    const svg = scopeBeautifulSvg(
      '<svg><defs><marker id="m"></marker></defs><path marker-end="url(#m)" fill="url(#page-gradient)" /></svg>',
      "d1",
    );
    expect(svg).toContain('marker-end="url(#d1-m)"');
    expect(svg).toContain('fill="url(#page-gradient)"');
  });

  it("sizes the diagram like Mermaid output: full width up to its natural size", () => {
    const raw = renderMermaidSVG("graph TD\n  A --> B", OPTIONS);
    const naturalWidth = /<svg\b[^>]*\swidth="([\d.]+)"/.exec(raw)?.[1];
    const root = /^<svg\b[^>]*>/.exec(scopeBeautifulSvg(raw, "d1"))?.[0] ?? "";

    expect(root).toContain('id="d1"');
    expect(root).toContain('width="100%"');
    expect(root).not.toMatch(/\sheight="/);
    expect(root).toMatch(/viewBox="0 0 [\d.]+ [\d.]+"/);
    expect(root).toContain(`max-width:${naturalWidth}px`);
    expect(root).toContain("--bg:var(--color-base-100)");
  });

  it("keeps separate diagrams from sharing marker ids", () => {
    const raw = renderMermaidSVG("graph TD\n  A --> B", OPTIONS);
    const ids = (svg: string) => Array.from(svg.matchAll(/<marker id="([^"]+)"/g), (m) => m[1]);
    const first = ids(scopeBeautifulSvg(raw, "d1"));
    const second = ids(scopeBeautifulSvg(raw, "d2"));
    expect(first.length).toBeGreaterThan(0);
    expect(first.filter((id) => second.includes(id))).toEqual([]);
  });

  it("removes the whole web font import, leaving only scoped rules", () => {
    const raw = renderMermaidSVG("classDiagram\n  A <|-- B", OPTIONS);
    expect(raw).toContain("@import");
    const css = styles(scopeBeautifulSvg(raw, "d1"));

    for (const fragment of ["display=swap", "500;600", "url(", "googleapis", "');"]) {
      expect(css).not.toContain(fragment);
    }
    const rules = Array.from(css.matchAll(/([^{}]*)\{[^{}]*\}/g), (match) => match[1].trim());
    expect(rules.length).toBeGreaterThan(0);
    for (const selectorList of rules) {
      for (const selector of selectorList.split(",")) {
        expect(selector.trim()).toMatch(/^#d1(?: [.#\w:-][\w.\s:#>-]*)?$/);
      }
    }
    // Nothing but whitespace remains outside the rules.
    expect(css.replace(/[^{}]*\{[^{}]*\}/g, "").trim()).toBe("");
    expect(css).toMatch(/#d1 text \{\s*font-family: inherit;?\s*\}/);
  });
});
