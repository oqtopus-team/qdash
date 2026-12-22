import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import type { TraceStep } from "@/types/agentChat";
import { ChatCodemodeCard } from "@/features/chat/ChatCodemodeCard";
import { expectNoA11yViolations } from "@/test/a11y";

afterEach(cleanup);

type ToolStep = Extract<TraceStep, { kind: "tool" }>;

const CODE = "const chips = await tools.qdash_list_chips({});\ntext(chips.length);";

const script = (fields: Partial<ToolStep> = {}): ToolStep => ({
  kind: "tool",
  id: "s1",
  tool: "codemode",
  label: "Code mode script",
  status: "done",
  startedAt: 0,
  endedAt: 2000,
  args: { code: CODE },
  ...fields,
});

const CALLS = [
  { name: "qdash_list_chips", status: "done", durationMs: 12 },
  { name: "qdash_get_qubit", status: "error", durationMs: 40, error: "QDash answered 503" },
  { name: "qdash_get_qubit", status: "done", durationMs: 8 },
  { name: "qdash_query", status: "done" },
];

function openSheet(title: RegExp | string) {
  const inspect = screen.getByRole("button", { name: /Inspect script/ });
  act(() => inspect.focus());
  fireEvent.click(inspect);
  return { inspect, sheet: screen.getByRole("dialog", { name: title }) };
}

const card = () => screen.getByTestId("codemode-card");

describe("ChatCodemodeCard", () => {
  it("summarizes a finished script: duration, calls, and failed calls", async () => {
    render(<ChatCodemodeCard step={script({ codemodeCalls: CALLS, output: "4" })} now={0} />);
    expect(card().getAttribute("data-status")).toBe("done");
    expect(card().textContent).toContain("Ran a script");
    expect(card().textContent).toContain("2s");
    expect(screen.getByText("4 calls")).toBeTruthy();
    expect(screen.getByText("1 failed").className).toContain("badge-error");
    expect(screen.queryByTestId("codemode-failure")).toBeNull();
    // The Inspect button's icon takes the labeled-button spacing hook.
    const inspect = screen.getByRole("button", { name: /Inspect script: Ran a script/ });
    expect(inspect.querySelector("[data-icon='inline-start']")).not.toBeNull();
    await expectNoA11yViolations();
  });

  it("shows why a script failed in one line", () => {
    render(
      <ChatCodemodeCard
        step={script({
          status: "error",
          output:
            "TypeError: chips is undefined\n\nTool calls: 1\ndone      qdash_list_chips (12 ms)",
        })}
        now={0}
      />,
    );
    expect(card().textContent).toContain("Script failed");
    expect(screen.getByTestId("codemode-failure").textContent).toBe(
      "TypeError: chips is undefined",
    );
    // Calls from an older session's output footer count too.
    expect(screen.getByText("1 call")).toBeTruthy();
  });

  it("shows a cancelled script as not run, without a duration", () => {
    render(<ChatCodemodeCard step={script({ status: "cancelled", endedAt: undefined })} now={0} />);
    expect(card().textContent).toContain("Script not run");
    expect(card().textContent).not.toMatch(/\d+s/);
  });

  it("shimmers while running and ticks its duration from now", () => {
    render(
      <ChatCodemodeCard step={script({ status: "running", endedAt: undefined })} now={3000} />,
    );
    const title = screen.getByText("Running a script");
    expect(title.className).toContain("loader-text-shimmer");
    expect(card().textContent).toContain("3s");
  });

  it("follows the code in place while the script is written", async () => {
    render(
      <ChatCodemodeCard
        step={script({
          status: "drafting",
          args: undefined,
          endedAt: undefined,
          draft: { code: "await tools." },
        })}
        now={0}
      />,
    );
    expect(screen.getByText("Writing a script").className).toContain("loader-text-shimmer");
    const toggle = screen.getByRole("button", { name: "Show code" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByTestId("live-code")).toBeNull();
    fireEvent.click(toggle);
    expect(screen.getByRole("button", { name: "Hide code" }).getAttribute("aria-expanded")).toBe(
      "true",
    );
    expect(screen.getByTestId("live-code").textContent).toContain("await tools.");
    await expectNoA11yViolations();
  });

  it("opens the sheet on the steps, and switches to the script and the output", async () => {
    render(
      <ChatCodemodeCard
        step={script({
          status: "error",
          codemodeCalls: CALLS,
          output: "printed 4\n\nTool calls: 4, 1 failed\ndone      qdash_list_chips (12 ms)",
        })}
        now={0}
      />,
    );
    const { inspect, sheet } = openSheet("Script failed");
    expect(within(sheet).getByText("Failed")).toBeTruthy();
    expect(within(sheet).getByText(/Code Mode script · 2s · 4 calls · 1 failed/)).toBeTruthy();

    const steps = within(sheet).getByRole("tab", { name: "Steps (4)" });
    expect(steps.getAttribute("aria-selected")).toBe("true");
    const list = within(sheet).getByTestId("codemode-calls");
    expect(within(list).getAllByRole("listitem")).toHaveLength(4);
    expect(within(list).getByText("List chips")).toBeTruthy();
    expect(within(list).getByText("12 ms")).toBeTruthy();
    expect(within(list).getByText("QDash answered 503")).toBeTruthy();
    expect(within(list).getAllByText("error")[0].className).toContain("badge-error");
    await expectNoA11yViolations(sheet);

    fireEvent.click(within(sheet).getByRole("tab", { name: "Script" }));
    expect(within(sheet).getByTestId("codemode-panel").getAttribute("data-tab")).toBe("script");
    expect(within(sheet).getByText("javascript")).toBeTruthy();
    expect(within(sheet).getByRole("button", { name: "Copy code" })).toBeTruthy();

    fireEvent.click(within(sheet).getByRole("tab", { name: "Output" }));
    // The printed text only; the call footer is in Steps.
    expect(within(sheet).getByTestId("codemode-output").textContent).toBe("printed 4");
    expect(within(sheet).getByText("Output · failed")).toBeTruthy();
    expect(within(sheet).getByRole("button", { name: "Copy output" })).toBeTruthy();
    await expectNoA11yViolations(sheet);

    fireEvent.keyDown(sheet, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(inspect));
  });

  it("opens on the script while it is written or made no calls, and on the output when it failed without calls", () => {
    const { unmount } = render(<ChatCodemodeCard step={script({ output: "ok" })} now={0} />);
    let { sheet } = openSheet("Ran a script");
    expect(within(sheet).getByRole("tab", { name: "Script" }).getAttribute("aria-selected")).toBe(
      "true",
    );
    fireEvent.click(within(sheet).getByRole("tab", { name: "Steps" }));
    expect(within(sheet).getByText("The script made no tool calls.")).toBeTruthy();
    unmount();

    const drafting = render(
      <ChatCodemodeCard
        step={script({ status: "drafting", args: undefined, draft: { code: "text(" } })}
        now={0}
      />,
    );
    ({ sheet } = openSheet("Writing a script"));
    expect(within(sheet).getByTestId("codemode-panel").getAttribute("data-tab")).toBe("script");
    expect(within(sheet).getByTestId("live-code")).toBeTruthy();
    drafting.unmount();

    render(
      <ChatCodemodeCard step={script({ status: "error", output: "SyntaxError: x" })} now={0} />,
    );
    ({ sheet } = openSheet("Script failed"));
    expect(within(sheet).getByTestId("codemode-panel").getAttribute("data-tab")).toBe("output");
  });

  it("counts every call of a capped list and says the steps are capped", async () => {
    const listed = Array.from({ length: 200 }, (_, i) => ({ name: `qdash_t${i}`, status: "done" }));
    render(
      <ChatCodemodeCard
        step={script({
          status: "error",
          codemodeCalls: listed,
          codemodeCallsTotal: 201,
          codemodeCallsFailed: 1,
        })}
        now={0}
      />,
    );
    expect(screen.getByText("201 calls")).toBeTruthy();
    expect(screen.getByText("1 failed").className).toContain("badge-error");
    const { sheet } = openSheet("Script failed");
    expect(within(sheet).getByText(/Code Mode script · 2s · 201 calls · 1 failed/)).toBeTruthy();
    expect(
      within(sheet).getByRole("tab", { name: "Steps (201)" }).getAttribute("aria-selected"),
    ).toBe("true");
    expect(within(sheet).getByTestId("codemode-calls-capped").textContent).toMatch(
      /^Showing the first 200 of 201 calls; failed calls past these/,
    );
    expect(
      within(within(sheet).getByTestId("codemode-calls")).getAllByRole("listitem"),
    ).toHaveLength(200);
    await expectNoA11yViolations(sheet);
  });

  it("says nothing of a cap when every call is listed", () => {
    render(<ChatCodemodeCard step={script({ codemodeCalls: CALLS })} now={0} />);
    const { sheet } = openSheet("Ran a script");
    expect(within(sheet).queryByTestId("codemode-calls-capped")).toBeNull();
  });

  it("says when a finished script printed nothing", () => {
    render(<ChatCodemodeCard step={script({ codemodeCalls: CALLS })} now={0} />);
    const { sheet } = openSheet("Ran a script");
    fireEvent.click(within(sheet).getByRole("tab", { name: "Output" }));
    expect(within(sheet).getByText("The script printed nothing.")).toBeTruthy();
    fireEvent.click(within(sheet).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
