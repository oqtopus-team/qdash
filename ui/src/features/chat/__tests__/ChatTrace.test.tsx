import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { usePacedText } from "../ToolStepDetails";

import { ChatTraceSummary, LiveTrace } from "../ChatTrace";
import { renderWithRouter } from "@/test/router";

afterEach(cleanup);

describe("ChatTrace", () => {
  it("shows which model judged a plot and what it was sent", () => {
    renderWithRouter(
      <LiveTrace
        steps={[
          {
            kind: "tool",
            id: "c1",
            tool: "qcal_evaluate",
            label: "Evaluate Calibration Plot",
            status: "done",
            startedAt: 0,
            endedAt: 1000,
            evaluation: {
              prompt:
                "Reference for this experiment:\n## Experiment: CheckRabi\n\nExperiment context:\nRabi on Q05",
              model: "vllm/nvidia/Ising-Calibration-1.5-31B-NVFP4",
              runId: "evr_1",
            },
          },
        ]}
      />,
    );
    expect(screen.getByText("vllm/nvidia/Ising-Calibration-1.5-31B-NVFP4")).toBeTruthy();
    expect(screen.getByText("What the model saw")).toBeTruthy();
    expect(screen.getByText("recorded as an evaluation").getAttribute("href")).toBe(
      "/evaluations/evr_1",
    );
    expect(screen.getByText(/## Experiment: CheckRabi/)).toBeTruthy();
    expect(screen.queryByText(/fallback/)).toBeNull();
  });

  it("flags a fallback judge and says nothing for ordinary tools", () => {
    renderWithRouter(
      <LiveTrace
        steps={[
          {
            kind: "tool",
            id: "c1",
            tool: "qcal_evaluate",
            label: "Evaluate Calibration Plot",
            status: "done",
            startedAt: 0,
            endedAt: 1000,
            evaluation: { prompt: "p", fallback: true },
          },
          {
            kind: "tool",
            id: "c2",
            tool: "qdash_get_figure",
            label: "Get figure",
            status: "done",
            startedAt: 0,
            endedAt: 1000,
          },
        ]}
      />,
    );
    expect(screen.getByText(/fallback, no calibration VLM configured/)).toBeTruthy();
    expect(screen.getByText("the conversation model")).toBeTruthy();
    expect(screen.getAllByText("What the model saw")).toHaveLength(1);
  });

  it("shows a classify call as a tool step while the classifier works", () => {
    renderWithRouter(
      <LiveTrace
        steps={[
          {
            kind: "tool",
            id: "k1",
            tool: "classify",
            label: "Classify",
            status: "running",
            startedAt: Date.now(),
            args: {
              question: "What most likely caused this fit failure?",
              categories: [
                { name: "readout_problem", description: "Weak or noisy readout." },
                { name: "drive_problem", description: "Drive amplitude or frequency off." },
              ],
              context: "Q04 rabi: fit did not converge; readout SNR 0.8",
            },
          },
        ]}
      />,
    );
    expect(screen.getByText("Classifying")).toBeTruthy();
    // The question is the row's preview, and the details list the candidates.
    expect(screen.getAllByText("What most likely caused this fit failure?").length).toBeGreaterThan(
      0,
    );
    expect(screen.getByText("readout_problem")).toBeTruthy();
    expect(screen.queryByTestId("classification-panel")).toBeNull();
  });

  it("shows what the classifier chose, which model it was, and every category's share", () => {
    renderWithRouter(
      <ChatTraceSummary
        trace={{
          durationMs: 2000,
          steps: [
            {
              kind: "tool",
              id: "k1",
              tool: "classify",
              label: "Classify",
              status: "done",
              startedAt: 0,
              endedAt: 800,
              args: {
                question: "What most likely caused this fit failure?",
                categories: [
                  { name: "readout_problem", description: "Weak or noisy readout." },
                  { name: "drive_problem", description: "Drive amplitude or frequency off." },
                ],
                context: "Q04 rabi: fit did not converge; readout SNR 0.8",
              },
              classification: {
                classifier: "system-one-classifier/Open-Jev",
                outcome: "classified",
                category: "readout_problem",
                probability: 0.8,
                margin: 0.6,
                probabilities: [
                  { category: "readout_problem", probability: 0.8 },
                  { category: "drive_problem", probability: 0.2 },
                ],
              },
            },
          ],
        }}
      />,
    );
    // A single call is its own row, with no group to open first.
    expect(screen.queryByTestId("tool-group-summary")).toBeNull();
    expect(screen.getByText("Classified as readout_problem")).toBeTruthy();
    expect(screen.getByText("Classified")).toBeTruthy();
    expect(screen.getByText("system-one-classifier/Open-Jev")).toBeTruthy();
    expect(screen.getByText(/80%, lead 60%/)).toBeTruthy();
    expect(screen.getByText("All categories")).toBeTruthy();
    expect(screen.getByLabelText("drive_problem probability").getAttribute("value")).toBe("20");
  });

  it("marks an unclear answer and a failed classification", () => {
    renderWithRouter(
      <LiveTrace
        steps={[
          {
            kind: "tool",
            id: "k1",
            tool: "classify",
            label: "Classify",
            status: "done",
            startedAt: 0,
            endedAt: 500,
            classification: {
              classifier: "c/jev",
              outcome: "ambiguous",
              category: "drive_problem",
              probability: 0.45,
              margin: 0.05,
            },
          },
          {
            kind: "tool",
            id: "k2",
            tool: "classify",
            label: "Classify",
            status: "error",
            startedAt: 0,
            endedAt: 5000,
            classification: {
              classifier: "c/jev",
              outcome: "failed",
              reason: "timed out after 5 s",
            },
          },
        ]}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Used 2 tools/ }));
    expect(screen.getByText("Classification unclear")).toBeTruthy();
    expect(screen.getByText("Unclear")).toBeTruthy();
    expect(screen.getByText("drive_problem")).toBeTruthy();
    expect(screen.getByText("Classification failed")).toBeTruthy();
    expect(screen.getByText("No answer")).toBeTruthy();
    expect(screen.getByText("The classifier gave no answer: timed out after 5 s.")).toBeTruthy();
    expect(screen.getAllByTestId("classification-panel")).toHaveLength(2);
  });

  it("shows code being written live, with the file it goes to", () => {
    renderWithRouter(
      <LiveTrace
        steps={[
          {
            kind: "tool",
            id: "c1",
            tool: "write",
            label: "Write",
            status: "drafting",
            startedAt: 0,
            draft: { path: "fit.py", content: "import numpy as np\nT1 = 2" },
            draftIndex: 0,
          },
        ]}
      />,
    );
    // Folded while it is written; the live code is one click away.
    const row = screen.getByRole("button", { name: /Writing fit.py/ });
    expect(row.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(row);
    expect(row.getAttribute("aria-expanded")).toBe("true");
    const live = screen.getByTestId("live-code");
    expect(live.textContent).toContain("fit.py · python");
    expect(live.textContent).toContain("import numpy as np");
    expect(live.textContent?.endsWith("T1 = 2▍")).toBe(true);
  });

  it("shows a finished command with its output and exit status", () => {
    renderWithRouter(
      <LiveTrace
        steps={[
          {
            kind: "tool",
            id: "c1",
            tool: "bash",
            label: "Bash",
            status: "error",
            startedAt: 0,
            endedAt: 2000,
            args: { command: "python fit.py" },
            output: "FileNotFoundError: data.csv",
            exitCode: 1,
          },
        ]}
      />,
    );
    // The row names the program only; the failure's last line stays visible while folded.
    const row = screen.getByRole("button", { name: /Ran python.*Failed/ });
    expect(row.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("$ python fit.py")).toBeNull();
    expect(screen.getByTestId("tool-failure-line").textContent).toBe("FileNotFoundError: data.csv");
    // Opened, the raw command, its output and the exit status are in the details.
    fireEvent.click(row);
    expect(screen.getByTestId("tool-code").textContent).toContain("python fit.py");
    expect(screen.queryByTestId("tool-failure-line")).toBeNull();
    expect(screen.getByText("FileNotFoundError: data.csv")).toBeTruthy();
    expect(screen.getByText("exit 1")).toBeTruthy();
  });

  it("shows a code mode script as a card whose sheet lists the calls it made", () => {
    renderWithRouter(
      <ChatTraceSummary
        trace={{
          durationMs: 3000,
          steps: [
            {
              kind: "tool",
              id: "s1",
              tool: "codemode",
              label: "Codemode",
              status: "done",
              startedAt: 0,
              endedAt: 2000,
              args: { code: "const chips = await tools.qdash_list_chips({});" },
              output: "B: 80 us\n\nTool calls: 1\nok        qdash_list_chips (12 ms)",
            },
          ],
        }}
      />,
    );
    const card = screen.getByTestId("codemode-card");
    expect(card.textContent).toMatch(/Ran a script.*2s.*1 call/);
    fireEvent.click(screen.getByRole("button", { name: /Inspect script/ }));
    const sheet = screen.getByRole("dialog", { name: "Ran a script" });
    expect(within(sheet).getByRole("tab", { name: /Steps/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(within(sheet).getByText("qdash_list_chips")).toBeTruthy();
    expect(within(sheet).getByText("12 ms")).toBeTruthy();
  });

  it("keeps a failed script's card in view while its group is folded", () => {
    renderWithRouter(
      <LiveTrace
        steps={[
          {
            kind: "tool",
            id: "b1",
            tool: "bash",
            label: "Bash",
            status: "done",
            startedAt: 0,
            endedAt: 500,
            args: { command: "ls" },
          },
          {
            kind: "tool",
            id: "s2",
            tool: "codemode",
            label: "Code mode script",
            status: "error",
            startedAt: 0,
            endedAt: 1000,
            args: { code: "await tools.qdash_list_cryostats({});" },
            output:
              "Script failed\n\nTool calls: 1, 1 failed\nerror     qdash_list_cryostats (3 ms): QDash answered 503",
          },
        ]}
      />,
    );
    const group = screen.getByTestId("tool-group-summary");
    expect(group.getAttribute("aria-expanded")).toBe("false");
    // The folded group shows the script's card, not a bare failure line.
    expect(screen.queryByTestId("tool-group-failure")).toBeNull();
    const [card] = screen.getAllByTestId("codemode-card");
    expect(card.closest("[hidden]")).toBeNull();
    expect(card.getAttribute("data-status")).toBe("error");
    expect(card.textContent).toMatch(/Script failed/);
    expect(card.textContent).toMatch(/1 failed/);
    expect(screen.getAllByTestId("codemode-failure")[0].textContent).toBe("Script failed");
  });

  it("keeps a sheet opened from a folded running script open, and current, once the script succeeds", () => {
    const bash = {
      kind: "tool" as const,
      id: "b1",
      tool: "bash",
      label: "Bash",
      status: "done" as const,
      startedAt: 0,
      endedAt: 500,
      args: { command: "ls" },
    };
    const running = {
      kind: "tool" as const,
      id: "s1",
      tool: "codemode",
      label: "Code mode script",
      status: "running" as const,
      startedAt: 0,
      args: { code: "await tools.qdash_list_chips({});" },
    };
    const { rerender } = renderWithRouter(<LiveTrace steps={[bash, running]} />);
    expect(screen.getByTestId("tool-group-summary").getAttribute("aria-expanded")).toBe("false");
    // The folded group shows the running script's card; its Inspect is the visible one.
    const inspect = screen
      .getAllByRole("button", { name: /Inspect script/ })
      .find((button) => !button.closest("[hidden]"));
    if (!inspect) throw new Error("the folded group shows no script card");
    fireEvent.click(inspect);
    expect(screen.getByRole("dialog", { name: "Running a script" })).toBeTruthy();

    rerender(
      <LiveTrace
        steps={[
          bash,
          {
            ...running,
            status: "done",
            endedAt: 2000,
            output: "4",
            codemodeCalls: [{ name: "qdash_list_chips", status: "done", durationMs: 12 }],
          },
        ]}
      />,
    );
    // The folded group no longer shows the succeeded script's card, but its sheet stays open.
    const sheet = screen.getByRole("dialog", { name: "Ran a script" });
    expect(within(sheet).getByText("Done")).toBeTruthy();
    expect(within(sheet).getByText("qdash_list_chips")).toBeTruthy();
    fireEvent.click(within(sheet).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("folds a finished workspace step in the summary until it is opened", () => {
    renderWithRouter(
      <ChatTraceSummary
        trace={{
          durationMs: 3000,
          steps: [
            {
              kind: "tool",
              id: "c1",
              tool: "bash",
              label: "Bash",
              status: "done",
              startedAt: 0,
              endedAt: 2000,
              args: { command: "python fit.py" },
              output: "T1 = 24.3 us",
            },
          ],
        }}
      />,
    );
    expect(
      screen.getByText("T1 = 24.3 us").closest("[aria-hidden]")?.getAttribute("aria-hidden"),
    ).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: /Ran/ }));
    expect(
      screen.getByText("T1 = 24.3 us").closest("[aria-hidden]")?.getAttribute("aria-hidden"),
    ).toBe("false");
  });

  it("paces streamed code so a burst is typed out over a moment, never trailing far", () => {
    vi.useFakeTimers();
    try {
      const { result, rerender } = renderHook(({ text }) => usePacedText(text), {
        initialProps: { text: "import" },
      });
      expect(result.current).toBe("import");
      const full = `import numpy as np\n${"x = 1\n".repeat(40)}`;
      rerender({ text: full });
      expect(result.current).toBe("import");
      act(() => vi.advanceTimersByTime(16));
      expect(result.current.length).toBeGreaterThan("import".length);
      expect(result.current.length).toBeLessThan(full.length);
      act(() => vi.advanceTimersByTime(400));
      expect(result.current).toBe(full);
      // A different text (a new draft) shows at once.
      rerender({ text: "print(1)" });
      expect(result.current).toBe("print(1)");
    } finally {
      vi.useRealTimers();
    }
  });

  it("puts a row's status and time beside its title, before the preview", () => {
    renderWithRouter(
      <LiveTrace
        steps={[
          {
            kind: "tool",
            id: "c1",
            tool: "qdash_execute_flow",
            label: "Execute flow",
            status: "error",
            startedAt: 0,
            endedAt: 2000,
            args: { name: "daily" },
          },
        ]}
      />,
    );
    const meta = screen.getByTestId("tool-step-meta");
    expect(meta.textContent).toBe("Failed2s");
    expect(meta.className).not.toContain("ml-auto");
    expect(meta.nextElementSibling?.textContent).toBe("flow daily");
  });
});
