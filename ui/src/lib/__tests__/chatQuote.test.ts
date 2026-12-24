// @vitest-environment happy-dom
import { afterEach, describe, expect, it } from "vite-plus/test";
import { MAX_QUOTE_CHARS, quoteMarkdown, selectedTextWithin, withQuote } from "../chatQuote";

afterEach(() => {
  window.getSelection()?.removeAllRanges();
  document.body.innerHTML = "";
});

describe("quoteMarkdown", () => {
  it("prefixes every line and marks blank lines inside the quote", () => {
    expect(quoteMarkdown("  T1 is 42 us.\n\n\n\nT2 is 30 us.\r\n")).toBe(
      "> T1 is 42 us.\n>\n> T2 is 30 us.",
    );
  });

  it("is empty for blank text", () => {
    expect(quoteMarkdown(" \n ")).toBe("");
  });

  it("cuts a long answer with an ellipsis", () => {
    const quote = quoteMarkdown("a".repeat(MAX_QUOTE_CHARS + 100));
    expect(quote).toBe(`> ${"a".repeat(MAX_QUOTE_CHARS)}…`);
    expect(quoteMarkdown("abc def", 4)).toBe("> abc…");
  });
});

describe("withQuote", () => {
  it("starts an empty draft with the quote and a blank line for the reply", () => {
    expect(withQuote("", "> q")).toBe("> q\n\n");
    expect(withQuote("  \n", "> q")).toBe("> q\n\n");
  });

  it("puts the quote after the text already written, as its own block", () => {
    expect(withQuote("Why?\n", "> q")).toBe("Why?\n\n> q\n\n");
  });

  it("leaves the draft alone for an empty quote", () => {
    expect(withQuote("Why?", "")).toBe("Why?");
  });
});

describe("selectedTextWithin", () => {
  const select = (node: Node) => {
    const range = document.createRange();
    range.selectNodeContents(node);
    window.getSelection()!.removeAllRanges();
    window.getSelection()!.addRange(range);
  };

  it("reads a selection inside the container only", () => {
    document.body.innerHTML = '<div id="a"><p id="p">T1 is 42 us.</p></div><p id="b">other</p>';
    const container = document.getElementById("a");
    expect(selectedTextWithin(container)).toBe("");
    select(document.getElementById("p")!);
    expect(selectedTextWithin(container)).toBe("T1 is 42 us.");
    select(document.getElementById("b")!);
    expect(selectedTextWithin(container)).toBe("");
    expect(selectedTextWithin(null)).toBe("");
  });
});
