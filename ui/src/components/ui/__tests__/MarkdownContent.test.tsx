import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { MarkdownContent } from "../MarkdownContent";

vi.mock("@/components/charts/ExpandablePlotlyChart", () => ({
  ExpandablePlotlyChart: ({ data }: { data: unknown[] }) => (
    <div data-testid="plotly-chart">{data.length} traces</div>
  ),
}));
vi.mock("@/components/ui/CodeBlock", () => ({
  CodeBlock: ({ language, children }: { language: string; children: string }) => (
    <div data-testid="code-block" data-language={language}>
      {children}
    </div>
  ),
}));
vi.mock("@/lib/chatMermaid", () => ({
  renderMermaid: vi.fn(async () => ({ status: "ok", svg: "<svg><text>diagram</text></svg>" })),
}));

const PNG = "data:image/png;base64,iVBORw0KGgo=";
const PLOTLY = '```json\n{"data":[{"x":[1],"y":[2]}],"layout":{"title":"T1"}}\n```';

afterEach(cleanup);

describe("MarkdownContent URL policy", () => {
  it("keeps inline base64 images", () => {
    render(<MarkdownContent content={`![plot](${PNG})`} />);
    expect(screen.getByAltText("plot")).toHaveAttribute("src", PNG);
  });

  it.each([
    ["javascript:alert(1)"],
    ["vbscript:msgbox(1)"],
    ["data:text/html,%3Cscript%3Ealert(1)%3C/script%3E"],
    ["data:image/svg+xml;base64,PHN2Zz4="],
  ])("shows the alt text instead of an image from %s", (src) => {
    const { container } = render(<MarkdownContent content={`![blocked](${src})`} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container).toHaveTextContent("blocked");
  });

  it.each([["javascript:alert(1)"], ["vbscript:msgbox(1)"], ["data:text/html,hi"], [PNG]])(
    "renders a link to %s as plain text",
    (href) => {
      const { container } = render(<MarkdownContent content={`[click](${href})`} />);
      expect(container.querySelector("a")).toBeNull();
      expect(container).toHaveTextContent("click");
    },
  );

  it("keeps web, mail, and relative links", () => {
    render(
      <MarkdownContent
        content={"[web](https://example.com) [mail](mailto:a@example.com) [rel](./doc.md)"}
      />,
    );
    expect(screen.getByRole("link", { name: "web" })).toHaveAttribute(
      "href",
      "https://example.com",
    );
    expect(screen.getByRole("link", { name: "mail" })).toHaveAttribute(
      "href",
      "mailto:a@example.com",
    );
    expect(screen.getByRole("link", { name: "rel" })).toHaveAttribute("href", "./doc.md");
  });

  it("drops invisible format characters from link URLs but not from code", () => {
    const { container } = render(
      <MarkdownContent
        content={
          "[result](\u200c/task-results/123) [web](https://example.com/\u200ba) [bad](java\u200cscript:alert(1)) `[code](\u200c/x)`"
        }
      />,
    );
    expect(screen.getByRole("link", { name: "result" })).toHaveAttribute(
      "href",
      "/task-results/123",
    );
    expect(screen.getByRole("link", { name: "web" })).toHaveAttribute(
      "href",
      "https://example.com/a",
    );
    expect(screen.queryByRole("link", { name: "bad" })).toBeNull();
    expect(container.querySelector("code")).toHaveTextContent("[code](\u200c/x)");
  });

  it("drops percent-encoded format characters before checking the scheme", () => {
    const { container } = render(
      <MarkdownContent
        content={
          "[link](%E2%80%8C/task-results/1) [bad](java%E2%80%8Cscript:alert(1)) [vb](vb%E2%80%8Bscript:x) [data](da%C2%ADta:text/html,hi)"
        }
      />,
    );
    expect(screen.getByRole("link", { name: "link" })).toHaveAttribute("href", "/task-results/1");
    expect(screen.queryByRole("link", { name: "bad" })).toBeNull();
    expect(screen.queryByRole("link", { name: "vb" })).toBeNull();
    expect(screen.queryByRole("link", { name: "data" })).toBeNull();
    expect(container.querySelectorAll("a")).toHaveLength(1);
  });
});

describe("MarkdownContent parsing", () => {
  it("keeps spaces in link URLs", () => {
    render(<MarkdownContent content={"[notes](<./run notes.md>)"} />);
    expect(screen.getByRole("link", { name: "notes" })).toHaveAttribute("href", "./run notes.md");
  });

  it("keeps leading lines between rules instead of reading them as frontmatter", () => {
    const { container } = render(
      <MarkdownContent content={"---\nImportant calibration note\n---\nRemaining text"} />,
    );
    expect(container).toHaveTextContent("Important calibration note");
    expect(container).toHaveTextContent("Remaining text");
  });

  it("renders indented code as a plain code block", () => {
    const { container } = render(<MarkdownContent content={"Run:\n\n    mise run check"} />);
    expect(container.querySelector("pre > code")).toHaveTextContent("mise run check");
    expect(screen.queryByTestId("code-block")).toBeNull();
  });
});

describe("MarkdownContent GFM", () => {
  it("renders tables, strikethrough, task lists, and autolinks", () => {
    const { container } = render(
      <MarkdownContent
        content={[
          "| qubit | T1 |",
          "| --- | ---: |",
          "| Q00 | 42 |",
          "",
          "~~stale~~ see https://example.com/run. or www.example.org, a@example.com, <b@example.com>",
          "",
          "- [x] calibrated",
          "- [ ] pending",
        ].join("\n")}
      />,
    );

    expect(screen.getByRole("columnheader", { name: "qubit" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "42" })).toHaveStyle({ textAlign: "right" });
    expect(container.querySelector("del")).toHaveTextContent("stale");
    expect(screen.getByRole("link", { name: "https://example.com/run" })).toHaveAttribute(
      "href",
      "https://example.com/run",
    );
    expect(screen.getByRole("link", { name: "www.example.org" })).toHaveAttribute(
      "href",
      "http://www.example.org",
    );
    for (const email of ["a@example.com", "b@example.com"]) {
      expect(screen.getByRole("link", { name: email })).toHaveAttribute("href", `mailto:${email}`);
    }
    const boxes = screen.getAllByRole("checkbox");
    expect(boxes.map((box) => (box as HTMLInputElement).checked)).toEqual([true, false]);
  });
});

describe("MarkdownContent mentions", () => {
  it("highlights mentions in paragraphs and list items", () => {
    render(<MarkdownContent content={"ping @alice now\n\n- ask @bob.k"} />);
    for (const name of ["@alice", "@bob.k"]) {
      expect(screen.getByText(name)).toHaveClass("bg-primary/15");
    }
  });

  it("highlights paragraph mentions in preview", () => {
    render(<MarkdownContent preview content="ping @alice now" />);
    expect(screen.getByText("@alice")).toHaveClass("bg-primary/15");
  });

  it("leaves code spans alone", () => {
    render(<MarkdownContent content={"`@alice`"} />);
    expect(screen.getByText("@alice").tagName).toBe("CODE");
  });
});

describe("MarkdownContent code", () => {
  it("renders a fenced block with a language as a CodeBlock without an extra pre", () => {
    const { container } = render(<MarkdownContent content={"```python\nprint(1)\n```"} />);
    const block = screen.getByTestId("code-block");
    expect(block).toHaveAttribute("data-language", "python");
    expect(block).toHaveTextContent("print(1)");
    expect(container.querySelector("pre")).toBeNull();
  });

  it("keeps a plain fenced block in a pre with inline-code styling", () => {
    const { container } = render(<MarkdownContent content={"```\nraw text\n```"} />);
    expect(screen.queryByTestId("code-block")).toBeNull();
    const code = container.querySelector("pre > code");
    expect(code).toHaveTextContent("raw text");
    expect(code).toHaveClass("bg-base-200");
  });

  it("styles inline code", () => {
    render(<MarkdownContent content={"run `mise run check`"} />);
    expect(screen.getByText("mise run check")).toHaveClass("bg-base-200", "rounded", "text-sm");
  });

  it("renders Plotly JSON as a chart and other JSON as code", async () => {
    const { container } = render(
      <MarkdownContent content={`${PLOTLY}\n\n\`\`\`json\n{"a":1}\n\`\`\``} />,
    );
    expect(await screen.findByTestId("plotly-chart")).toHaveTextContent("1 traces");
    expect(screen.getByTestId("code-block")).toHaveAttribute("data-language", "json");
    expect(container.querySelector("pre")).toBeNull();
  });

  it("renders mermaid blocks as diagrams", async () => {
    const { container } = render(<MarkdownContent content={"```mermaid\ngraph TD\n```"} />);
    expect(await screen.findByText("diagram")).toBeInTheDocument();
    expect(container.querySelector("pre")).toBeNull();
    expect(screen.queryByTestId("code-block")).toBeNull();
  });
});

describe("MarkdownContent preview", () => {
  it("replaces attachments with badges", () => {
    const { container } = render(
      <MarkdownContent
        preview
        content={[
          `![plot](${PNG})`,
          "```mermaid\ngraph TD\n```",
          PLOTLY,
          "```python\nprint(1)\n```",
          "inline `code`",
        ].join("\n\n")}
      />,
    );

    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("pre")).toBeNull();
    for (const label of ["image", "diagram", "chart", "python"]) {
      expect(screen.getByText(label)).toHaveClass("not-prose");
    }
    expect(screen.getByText("code")).toHaveClass("bg-base-200");
    expect(screen.queryByTestId("plotly-chart")).toBeNull();
    expect(screen.queryByTestId("code-block")).toBeNull();
  });

  it("applies compact prose classes only in preview", () => {
    const { container, rerender } = render(<MarkdownContent content="x" className="extra" />);
    const root = container.firstElementChild;
    expect(root).toHaveClass("prose", "prose-sm", "max-w-none", "extra");
    expect(root).not.toHaveClass("prose-p:my-0");
    rerender(<MarkdownContent preview content="x" />);
    expect(container.firstElementChild).toHaveClass("prose-p:my-0", "prose-img:my-0");
  });
});

describe("MarkdownContent heading anchors", () => {
  // The renderer's own ids are ASCII-only and collapse runs ("fit-rules"); task.md links
  // follow GitHub's slugs, which keep each dropped character's space ("fit--rules").
  it("gives every heading a GitHub-style id that a section link scrolls to", () => {
    render(
      <MarkdownContent
        content={
          "# CheckT1\n\n## Failure Modes\n\n### Evaluation criteria (v2)\n\n#### `fit` & **rules**"
        }
      />,
    );

    expect(screen.getByRole("heading", { name: "CheckT1" })).toHaveAttribute("id", "checkt1");
    const failureModes = screen.getByRole("heading", { name: "Failure Modes" });
    expect(failureModes).toHaveAttribute("id", "failure-modes");
    expect(failureModes).toHaveClass("scroll-mt-20");
    expect(screen.getByRole("heading", { name: "Evaluation criteria (v2)" })).toHaveAttribute(
      "id",
      "evaluation-criteria-v2",
    );
    expect(screen.getByRole("heading", { name: "fit & rules" })).toHaveAttribute(
      "id",
      "fit--rules",
    );
  });

  it("anchors repeated headings uniquely in order, and the same way on every render", () => {
    const content = [
      "## Failure Modes 1",
      "## Failure Modes",
      "## Failure Modes",
      "> ## Failure Modes",
      "## Failure Modes",
    ].join("\n\n");
    const ids = () => screen.getAllByRole("heading").map((heading) => heading.getAttribute("id"));
    const { rerender } = render(<MarkdownContent content={content} />);

    const expected = [
      "failure-modes-1",
      "failure-modes",
      "failure-modes-2",
      "failure-modes-3",
      "failure-modes-4",
    ];
    expect(ids()).toEqual(expected);
    rerender(<MarkdownContent content={content} className="mt-2" />);
    expect(ids()).toEqual(expected);
    rerender(<MarkdownContent content={content} />);
    expect(ids()).toEqual(expected);
  });
});
