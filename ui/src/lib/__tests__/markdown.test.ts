import { parseMarkdown } from "@tanstack/markdown/parser";
import type { BlockNode, InlineNode } from "@tanstack/markdown";
import { describe, expect, it } from "vite-plus/test";

import { createHeadingSlugger, headingSlug, markdownOptions, safeUrlTransform } from "../markdown";

function parse(source: string): BlockNode[] {
  return parseMarkdown(source, markdownOptions).children;
}

function inlines(source: string): InlineNode[] {
  const [block] = parse(source);
  if (block?.type !== "paragraph") throw new Error(`expected a paragraph, got ${block?.type}`);
  return block.children;
}

function links(source: string): Array<[string, string]> {
  return inlines(source).flatMap((node) =>
    node.type === "link"
      ? [[node.href, node.children.map((c) => (c.type === "text" ? c.value : "")).join("")]]
      : [],
  );
}

describe("safeUrlTransform", () => {
  it.each([
    ["./my plot.png", "image", "./my plot.png"],
    ["  docs/a b.md  ", "link", "docs/a b.md"],
    ["https://example.com/a b", "link", "https://example.com/a b"],
    ["mailto:a@example.com", "link", "mailto:a@example.com"],
    ["tel:+81", "link", "tel:+81"],
    ["#anchor", "link", "#anchor"],
    ["data:image/png;base64,iVBO", "image", "data:image/png;base64,iVBO"],
    ["./a\tb.png", "image", "./ab.png"],
    ["\u200c/task-results/123", "link", "/task-results/123"],
    ["%E2%80%8C/task-results/1", "link", "/task-results/1"],
    ["%ef%bb%bf/a%E2%80%8Bb%20c", "link", "/ab%20c"],
    ["/%E3%83%86%E3%82%B9%E3%83%88", "link", "/%E3%83%86%E3%82%B9%E3%83%88"],
    ["/bad%E2%80%FF", "link", "/bad%E2%80%FF"],
    ["\ufeff\u200b/executions/e1\u2060", "link", "/executions/e1"],
    ["https://exa\u00admple.com/\u202ea", "link", "https://example.com/a"],
    ["/forum/\u30c6\u30b9\u30c8", "link", "/forum/\u30c6\u30b9\u30c8"],
  ] as const)("accepts %j as %s", (url, kind, expected) => {
    expect(safeUrlTransform(url, kind)).toBe(expected);
  });

  it.each([
    ["javascript:alert(1)", "link"],
    ["java script:alert(1)", "link"],
    ["java\tscript:alert(1)", "image"],
    ["JAVASCRIPT:alert(1)", "link"],
    ["java\u200cscript:alert(1)", "link"],
    ["java%E2%80%8Cscript:alert(1)", "link"],
    ["%E2%80%8Bjavascript:alert(1)", "link"],
    ["vb%E2%80%8Dscript:msgbox(1)", "image"],
    ["da%C2%ADta:text/html,hi", "link"],
    ["\u200bjavascript:alert(1)", "link"],
    ["java\u00adscript:alert(1)", "image"],
    ["vbscript:msgbox(1)", "image"],
    ["data:text/html,hi", "link"],
    ["data:image/png;base64,iVBO", "link"],
    ["data:image/svg+xml;base64,PHN2Zz4=", "image"],
    ["", "image"],
  ] as const)("rejects %j as %s", (url, kind) => {
    expect(safeUrlTransform(url, kind)).toBeNull();
  });
});

describe("markdownOptions", () => {
  it("keeps spaces in angle-bracket destinations", () => {
    expect(inlines("![plot](<./my plot.png>)")).toEqual([
      { type: "image", src: "./my plot.png", alt: "plot" },
    ]);
    expect(links("[doc](<./my doc.md>)")).toEqual([["./my doc.md", "doc"]]);
  });

  it("keeps a leading block between rules as content", () => {
    const blocks = parse("---\nImportant calibration note\n---\nRemaining text");
    expect(blocks).toMatchObject([
      { type: "thematicBreak" },
      { type: "paragraph", children: [{ value: "Important calibration note" }] },
      { type: "thematicBreak" },
      { type: "paragraph", children: [{ value: "Remaining text" }] },
    ]);
  });

  it("links www, bare email, and angle-bracket email addresses", () => {
    expect(links("see www.example.com/run?q=1. or a.b+c@example.co.jp, <x@example.com>")).toEqual([
      ["http://www.example.com/run?q=1", "www.example.com/run?q=1"],
      ["mailto:a.b+c@example.co.jp", "a.b+c@example.co.jp"],
      ["mailto:x@example.com", "x@example.com"],
    ]);
  });

  it("trims unbalanced parentheses from www links", () => {
    expect(links("(www.example.com/a_(b))")).toEqual([
      ["http://www.example.com/a_(b)", "www.example.com/a_(b)"],
    ]);
  });

  it("trims a long run of unbalanced parentheses in linear time", () => {
    const started = performance.now();
    expect(links(`www.example.com${")".repeat(10_000)}`)).toEqual([
      ["http://www.example.com", "www.example.com"],
    ]);
    expect(links(`(www.example.com/(a)${").".repeat(10_000)}`)).toEqual([
      ["http://www.example.com/(a)", "www.example.com/(a)"],
    ]);
    expect(performance.now() - started).toBeLessThan(200);
  });

  it("links inside emphasis and table cells but not code spans or links", () => {
    expect(links("**www.example.com**")).toEqual([]);
    const [strong] = inlines("**www.example.com**");
    expect(strong).toMatchObject({ type: "strong", children: [{ type: "link" }] });
    expect(inlines("`www.example.com a@example.com`")).toEqual([
      { type: "inlineCode", value: "www.example.com a@example.com" },
    ]);
    expect(links("[www.example.com](https://other.example)")).toEqual([
      ["https://other.example", "www.example.com"],
    ]);
    expect(links("https://example.com/a@b.com")).toEqual([
      ["https://example.com/a@b.com", "https://example.com/a@b.com"],
    ]);
    const [table] = parse("| a |\n| - |\n| www.example.com |");
    expect(table).toMatchObject({
      type: "table",
      rows: [[{ children: [{ type: "link", href: "http://www.example.com" }] }]],
    });
  });

  it("leaves mentions, path-like text, and invalid candidates as text", () => {
    for (const source of ["ping @alice.b", "a/www.example.com", "x@y", "a_@example.com-", "www."]) {
      expect(links(source)).toEqual([]);
    }
  });

  it("parses indented code blocks after a blank line", () => {
    expect(parse("Run:\n\n    mise run check\n\n    mise run test\n\nDone")).toEqual([
      { type: "paragraph", children: [{ type: "text", value: "Run:" }] },
      { type: "code", value: "mise run check\n\nmise run test" },
      { type: "paragraph", children: [{ type: "text", value: "Done" }] },
    ]);
    expect(parse("\tcode")).toEqual([{ type: "code", value: "code" }]);
  });

  it.each([
    ["a heading", "# Title\n    code", "heading"],
    ["a thematic break", "---\n    code", "thematicBreak"],
    ["a closed fence", "```\nfenced\n```\n    code", "code"],
  ])("opens indented code right after %s", (_name, source, first) => {
    expect(parse(source)).toMatchObject([{ type: first }, { type: "code", value: "code" }]);
  });

  it.each([
    ["text", "para\n    continued", "para\ncontinued"],
    ["a list marker", "para\n    - item", undefined],
  ])("does not let an indented %s line interrupt a paragraph", (_name, source, text) => {
    const blocks = parse(source);
    expect(blocks.map((block) => block.type)).not.toContain("code");
    if (text !== undefined) {
      expect(blocks).toEqual([{ type: "paragraph", children: [{ type: "text", value: text }] }]);
    }
  });

  it("keeps nested lists and list continuation paragraphs", () => {
    const [list] = parse("- a\n    - nested\n\n  continued\n\n- b\n\n      code in item");
    expect(list).toMatchObject({
      type: "list",
      items: [
        {
          children: [
            { type: "paragraph" },
            { type: "list", items: [{ children: [{ type: "paragraph" }] }] },
            { type: "paragraph", children: [{ type: "text", value: "continued" }] },
          ],
        },
        { children: [{ type: "paragraph" }, { type: "code", value: "code in item" }] },
      ],
    });
  });
});

describe("headingSlug", () => {
  it.each([
    ["Failure Modes", "failure-modes"],
    ["Evaluation Criteria", "evaluation-criteria"],
    ["  T1 (fit) & Q-factor  ", "t1-fit--q-factor"],
    ["snake_case_rule", "snake_case_rule"],
    ["判定基準", "判定基準"],
  ])("anchors %j as %j, as GitHub does", (heading, slug) => {
    expect(headingSlug(heading)).toBe(slug);
  });
});

describe("createHeadingSlugger", () => {
  it("numbers repeats in order and skips a suffix another heading claimed", () => {
    const slug = createHeadingSlugger();
    expect(
      ["Failure Modes", "Failure Modes 1", "Failure Modes", "Failure Modes", "!!"].map(slug),
    ).toEqual([
      "failure-modes",
      "failure-modes-1",
      "failure-modes-2",
      "failure-modes-3",
      "section",
    ]);
  });
});
