import { cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { resetMermaidCache } from "@/lib/chatMermaid";
import { MarkdownContent } from "../MarkdownContent";

const mermaid = vi.hoisted(() => ({
  rendering: 0,
  overlapped: false,
  initialize: vi.fn(),
  render: vi.fn(),
}));
vi.mock("mermaid", () => ({ default: mermaid }));
// Drive every diagram through the Mermaid fallback; chatMermaid.test.ts covers the fast renderer.
vi.mock("beautiful-mermaid", () => ({
  renderMermaidSVG: () => {
    throw new Error("unsupported");
  },
}));
vi.mock("@/contexts/ThemeContext", () => ({ useIsDarkTheme: () => false }));

const NOTE = '```mermaid\ngraph TD\n  N1[Note] --> N2\n  click N1 href "https://example.com"\n```';

beforeEach(() => {
  resetMermaidCache();
  mermaid.rendering = 0;
  mermaid.overlapped = false;
  mermaid.initialize.mockReset();
  mermaid.render.mockReset();
  mermaid.render.mockImplementation(async (_id: string, source: string) => {
    if (mermaid.rendering > 0) mermaid.overlapped = true;
    mermaid.rendering += 1;
    await new Promise((resolve) => setTimeout(resolve, 5));
    mermaid.rendering -= 1;
    const label = source.includes("Note") ? "Note" : "Answer";
    return {
      svg: `<svg viewBox="0 0 10 10"><a href="https://example.com" onclick="alert(1)"><text>${label}</text></a></svg>`,
    };
  });
});

afterEach(cleanup);

describe("MarkdownContent Mermaid diagrams", () => {
  it("renders through the shared strict renderer, keeping sanitized links", async () => {
    const { container } = render(<MarkdownContent content={NOTE} />);

    await waitFor(() => expect(container.querySelector("svg")).toHaveTextContent("Note"));
    const anchor = container.querySelector("svg a");
    expect(anchor).toHaveAttribute("href", "https://example.com");
    expect(anchor).not.toHaveAttribute("onclick");
    expect(mermaid.initialize).toHaveBeenCalledWith(
      expect.objectContaining({ theme: "default", securityLevel: "strict" }),
    );
  });

  it("shows the source when the diagram cannot be rendered", async () => {
    mermaid.render.mockRejectedValue(new Error("Parse error"));
    const { container } = render(<MarkdownContent content={NOTE} />);
    await waitFor(() => expect(container).toHaveTextContent("N1[Note] --> N2"));
    expect(container.querySelector("svg")).toBeNull();
  });
});
