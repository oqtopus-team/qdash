import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { cloneElement } from "react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";
import { resetFeatures, setFeatureUnavailable } from "@/test/runtimeCapabilities";

import { FlowExecuteConfirmModal } from "../FlowExecuteConfirmModal";

vi.mock(
  "@/contexts/RuntimeCapabilitiesContext",
  async () => (await import("@/test/runtimeCapabilities")).runtimeCapabilitiesMocks,
);

afterEach(cleanup);

const props = {
  flowName: "calibration",
  username: "user",
  chipId: "chip-1",
  description: "",
  tags: "",
  onConfirm: vi.fn(),
  onClose: vi.fn(),
};

describe("FlowExecuteConfirmModal availability", () => {
  it("blocks a conflict appearing while confirmation is open, then allows a released target", () => {
    const onConfirm = vi.fn();
    const { rerender } = render(
      <FlowExecuteConfirmModal {...props} onConfirm={onConfirm} disabledReason={null} />,
    );
    expect(screen.getByRole("button", { name: "Execute" })).toBeEnabled();
    rerender(
      <FlowExecuteConfirmModal
        {...props}
        onConfirm={onConfirm}
        disabledReason="Another calibration is using this hardware."
      />,
    );
    const button = screen.getByRole("button", { name: "Execute" });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription("Another calibration is using this hardware.");
    fireEvent.click(button);
    expect(onConfirm).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeEnabled();
    rerender(<FlowExecuteConfirmModal {...props} onConfirm={onConfirm} disabledReason={null} />);
    fireEvent.click(screen.getByRole("button", { name: "Execute" }));
    expect(onConfirm).toHaveBeenCalledOnce();
  });

  it.each(["Checking hardware availability…", "Unable to check hardware availability."])(
    "explains why confirmation is disabled: %s",
    (reason) => {
      render(<FlowExecuteConfirmModal {...props} disabledReason={reason} />);
      expect(screen.getByRole("button", { name: "Execute" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "Execute" })).toHaveAccessibleDescription(reason);
    },
  );
});

it("prefills code defaults and leaves the code in control until edited", () => {
  const onConfirm = vi.fn();
  render(
    <FlowExecuteConfirmModal
      {...props}
      disabledReason={null}
      onConfirm={onConfirm}
      targetDefaults={{ mux_ids: [1, 3], exclude_qids: ["5"] }}
    />,
  );
  expect(screen.getByRole("textbox", { name: "MUX IDs" })).toHaveValue("1, 3");
  expect(screen.getByRole("textbox", { name: "Excluded qubit IDs" })).toHaveValue("5");
  fireEvent.click(screen.getByRole("button", { name: "Execute" }));
  expect(onConfirm).toHaveBeenCalledWith(undefined);
});

it("validates edited IDs, switches target types, and can restore code defaults", async () => {
  const onConfirm = vi.fn();
  render(
    <FlowExecuteConfirmModal
      {...props}
      disabledReason={null}
      onConfirm={onConfirm}
      targetDefaults={{ mux_ids: [1], exclude_qids: ["5"] }}
    />,
  );
  fireEvent.change(screen.getByRole("textbox", { name: "MUX IDs" }), { target: { value: "2, 2" } });
  expect(screen.getByRole("button", { name: "Execute" })).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox", { name: "MUX IDs" }), { target: { value: "-1" } });
  expect(screen.getByRole("button", { name: "Execute" })).toBeDisabled();
  fireEvent.change(screen.getByRole("combobox", { name: "Target type" }), {
    target: { value: "qubit" },
  });
  expect(screen.getByRole("button", { name: "Execute" })).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox", { name: "Qubit IDs" }), {
    target: { value: "8, 9" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Execute" }));
  await waitFor(() => expect(onConfirm).toHaveBeenLastCalledWith({ qids: ["8", "9"] }));
  fireEvent.click(screen.getByRole("button", { name: "Use code defaults" }));
  expect(screen.getByRole("textbox", { name: "MUX IDs" })).toHaveValue("1");
  fireEvent.click(screen.getByRole("button", { name: "Execute" }));
  expect(onConfirm).toHaveBeenLastCalledWith(undefined);
});

it("submits explicit MUX targets even when defaults cannot be resolved", async () => {
  const onConfirm = vi.fn();
  render(<FlowExecuteConfirmModal {...props} disabledReason={null} onConfirm={onConfirm} />);
  fireEvent.change(screen.getByRole("textbox", { name: "MUX IDs" }), { target: { value: "0, 2" } });
  fireEvent.change(screen.getByRole("textbox", { name: "Excluded qubit IDs" }), {
    target: { value: "1" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Execute" }));
  await waitFor(() =>
    expect(onConfirm).toHaveBeenCalledWith({ mux_ids: [0, 2], exclude_qids: ["1"] }),
  );
});

it("shows no target error until the targets change", () => {
  render(<FlowExecuteConfirmModal {...props} disabledReason={null} />);
  expect(screen.getByRole("textbox", { name: "MUX IDs" })).toHaveValue("");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Execute" })).toBeEnabled();
  fireEvent.change(screen.getByRole("textbox", { name: "MUX IDs" }), { target: { value: " " } });
  expect(screen.getByRole("alert")).toHaveTextContent("Enter at least one target ID.");
});

it("blocks an invalid submission and explains the problem", async () => {
  const onConfirm = vi.fn();
  render(<FlowExecuteConfirmModal {...props} disabledReason={null} onConfirm={onConfirm} />);
  const field = screen.getByRole("textbox", { name: "MUX IDs" });
  fireEvent.change(field, { target: { value: "1, 01" } });
  const alert = screen.getByRole("alert");
  expect(alert).toHaveTextContent("Remove duplicate target IDs.");
  expect(field).toHaveAttribute("aria-invalid", "true");
  expect(field).toHaveAccessibleDescription("Remove duplicate target IDs.");
  fireEvent.change(screen.getByRole("textbox", { name: "Excluded qubit IDs" }), {
    target: { value: "x" },
  });
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Use non-negative integer IDs separated by commas or spaces.",
  );
  const button = screen.getByRole("button", { name: "Execute" });
  expect(button).toBeDisabled();
  expect(button).toHaveAccessibleDescription(
    "Use non-negative integer IDs separated by commas or spaces.",
  );
  fireEvent.click(button);
  await Promise.resolve();
  expect(onConfirm).not.toHaveBeenCalled();
});

it("submits normalized MUX IDs and exclusions", async () => {
  const onConfirm = vi.fn();
  render(<FlowExecuteConfirmModal {...props} disabledReason={null} onConfirm={onConfirm} />);
  fireEvent.change(screen.getByRole("textbox", { name: "MUX IDs" }), {
    target: { value: " 01,\n 2  10 " },
  });
  fireEvent.change(screen.getByRole("textbox", { name: "Excluded qubit IDs" }), {
    target: { value: "05 7" },
  });
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Execute" }));
  await waitFor(() =>
    expect(onConfirm).toHaveBeenCalledWith({ mux_ids: [1, 2, 10], exclude_qids: ["05", "7"] }),
  );
  expect(onConfirm).toHaveBeenCalledOnce();
});

describe("coupling pair targets", () => {
  it("offers coupling pairs only to compatible flows", () => {
    const { unmount } = render(<FlowExecuteConfirmModal {...props} disabledReason={null} />);
    expect(screen.queryByRole("option", { name: "Coupling pairs" })).not.toBeInTheDocument();
    unmount();
    render(
      <FlowExecuteConfirmModal {...props} disabledReason={null} targetModes={["coupling_pairs"]} />,
    );
    expect(screen.queryByRole("combobox", { name: "Target type" })).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Coupling pairs" })).toHaveValue("");
  });

  it("submits control-target pairs in order and keeps their direction", async () => {
    const onConfirm = vi.fn();
    render(
      <FlowExecuteConfirmModal
        {...props}
        disabledReason={null}
        onConfirm={onConfirm}
        targetModes={["coupling_pairs"]}
      />,
    );
    fireEvent.change(screen.getByRole("textbox", { name: "Coupling pairs" }), {
      target: { value: " 63-85, 85-63\n64-42  39-61\n" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Execute" }));
    expect(screen.getByText(/scheduler groups exactly these pairs/)).toBeInTheDocument();
    await waitFor(() =>
      expect(onConfirm).toHaveBeenCalledWith({
        coupling_pairs: [
          ["63", "85"],
          ["85", "63"],
          ["64", "42"],
          ["39", "61"],
        ],
      }),
    );
  });

  it.each([
    ["63-85-1", "Use control-target pairs"],
    ["63, 85", "Use control-target pairs"],
    ["(63, 85)", "Use control-target pairs"],
    ["63-85, (64, 42)", "Use control-target pairs"],
    ["63 - 85", "Use control-target pairs"],
    ["63-x", "Use control-target pairs"],
    ["63-63", "Each pair needs two different qubits."],
    ["63-85\n63-85", "Remove duplicate coupling pairs."],
    ["  ", "Enter at least one coupling pair."],
  ])("blocks invalid pairs: %s", (value, message) => {
    const onConfirm = vi.fn();
    render(
      <FlowExecuteConfirmModal
        {...props}
        disabledReason={null}
        onConfirm={onConfirm}
        targetModes={["coupling_pairs"]}
      />,
    );
    fireEvent.change(screen.getByRole("textbox", { name: "Coupling pairs" }), {
      target: { value },
    });
    expect(screen.getByRole("alert")).toHaveTextContent(message);
    const button = screen.getByRole("button", { name: "Execute" });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("prefills pair defaults and leaves the code in control until edited", () => {
    const onConfirm = vi.fn();
    render(
      <FlowExecuteConfirmModal
        {...props}
        disabledReason={null}
        onConfirm={onConfirm}
        targetModes={["coupling_pairs"]}
        targetDefaults={{
          coupling_pairs: [
            ["0", "1"],
            ["5", "4"],
          ],
        }}
      />,
    );
    const field = screen.getByRole("textbox", { name: "Coupling pairs" });
    expect(field).toHaveValue("0-1, 5-4");
    fireEvent.click(screen.getByRole("button", { name: "Execute" }));
    expect(onConfirm).toHaveBeenLastCalledWith(undefined);
    fireEvent.change(field, { target: { value: "1-0" } });
    fireEvent.click(screen.getByRole("button", { name: "Use code defaults" }));
    expect(field).toHaveValue("0-1, 5-4");
    fireEvent.click(screen.getByRole("button", { name: "Execute" }));
    expect(onConfirm).toHaveBeenLastCalledWith(undefined);
  });

  it("keeps the ID field working across target types and restores the default type", async () => {
    const onConfirm = vi.fn();
    render(
      <FlowExecuteConfirmModal
        {...props}
        disabledReason={null}
        onConfirm={onConfirm}
        targetModes={["mux_ids", "coupling_pairs"]}
        targetDefaults={{ mux_ids: [1], exclude_qids: ["5"] }}
      />,
    );
    const select = screen.getByRole("combobox", { name: "Target type" });
    fireEvent.change(select, { target: { value: "pairs" } });
    const pairsField = screen.getByRole("textbox", { name: "Coupling pairs" });
    expect(pairsField).toHaveValue("");
    fireEvent.change(pairsField, { target: { value: "0-1" } });
    fireEvent.change(select, { target: { value: "mux" } });
    expect(screen.getByRole("textbox", { name: "MUX IDs" })).toHaveValue("");
    expect(screen.getByRole("textbox", { name: "Excluded qubit IDs" })).toHaveValue("5");
    fireEvent.change(select, { target: { value: "pairs" } });
    fireEvent.click(screen.getByRole("button", { name: "Use code defaults" }));
    expect(screen.getByRole("combobox", { name: "Target type" })).toHaveValue("mux");
    expect(screen.getByRole("textbox", { name: "MUX IDs" })).toHaveValue("1");
    fireEvent.change(screen.getByRole("textbox", { name: "MUX IDs" }), {
      target: { value: "2 3" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Execute" }));
    await waitFor(() =>
      expect(onConfirm).toHaveBeenCalledWith({ mux_ids: [2, 3], exclude_qids: ["5"] }),
    );
  });

  it.each([undefined, ["mux_ids", "qids"] as const])(
    "ignores pair defaults the flow cannot accept (modes: %s)",
    (targetModes) => {
      const onConfirm = vi.fn();
      render(
        <FlowExecuteConfirmModal
          {...props}
          disabledReason={null}
          onConfirm={onConfirm}
          targetModes={targetModes ? [...targetModes] : undefined}
          targetDefaults={{ coupling_pairs: [["0", "1"]] }}
        />,
      );
      expect(screen.queryByRole("textbox", { name: "Coupling pairs" })).not.toBeInTheDocument();
      expect(screen.queryByRole("option", { name: "Coupling pairs" })).not.toBeInTheDocument();
      expect(screen.getByRole("combobox", { name: "Target type" })).toHaveValue("mux");
      expect(screen.getByRole("textbox", { name: "MUX IDs" })).toHaveValue("");
      expect(screen.getByText(/Targets are dynamic, unset, or differ/)).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Execute" }));
      expect(onConfirm).toHaveBeenLastCalledWith(undefined);

      fireEvent.change(screen.getByRole("combobox", { name: "Target type" }), {
        target: { value: "qubit" },
      });
      fireEvent.change(screen.getByRole("textbox", { name: "Qubit IDs" }), {
        target: { value: "4" },
      });
      fireEvent.click(screen.getByRole("button", { name: "Use code defaults" }));
      expect(screen.queryByRole("textbox", { name: "Coupling pairs" })).not.toBeInTheDocument();
      expect(screen.getByRole("textbox", { name: "MUX IDs" })).toHaveValue("");
      fireEvent.click(screen.getByRole("button", { name: "Execute" }));
      expect(onConfirm).toHaveBeenLastCalledWith(undefined);
      expect(onConfirm).not.toHaveBeenCalledWith(
        expect.objectContaining({ coupling_pairs: expect.anything() }),
      );
    },
  );
});

const manualPlan = (status: "resolved" | "invalid" | "unresolved" = "resolved") => ({
  status: "ready" as const,
  plan: {
    flow_name: "calibration",
    chip_id: "chip-1",
    source_updated_at: "2026-11-01T00:00:00",
    status,
    reason: status === "unresolved" ? "the entrypoint calls helper(), which is not followed" : null,
    runs:
      status === "unresolved"
        ? []
        : [
            {
              targets: { qids: ["0", "8", "1", "9"], exclude_qids: [] },
              steps: [
                {
                  index: 1,
                  type: "OneQubit",
                  name: "rabi",
                  scope: "qubit" as const,
                  execution_mode: "manual",
                  schedule: "manual" as const,
                  rounds: [
                    { number: 1, targets: ["0", "8"] },
                    { number: 2, targets: ["1", "9"] },
                  ],
                  tasks: ["CheckRabi"],
                  summary: "Runs 2 rounds in the order written.",
                  issues:
                    status === "invalid"
                      ? [{ round: 2, targets: ["1", "9"], message: "qubits share MUX 0" }]
                      : [],
                  unchecked: [],
                },
              ],
            },
          ],
    issues: [],
    has_manual_rounds: true,
    target_override_allowed: false,
    target_override_reason: "This workflow runs manual rounds.",
  },
});

describe("FlowExecuteConfirmModal tabs and execution preview", () => {
  it("switches tabs with the keyboard and keeps edited targets", () => {
    render(<FlowExecuteConfirmModal {...props} disabledReason={null} />);
    const settings = screen.getByRole("tab", { name: "Settings" });
    expect(settings).toHaveAttribute("aria-selected", "true");
    fireEvent.change(screen.getByRole("textbox", { name: "MUX IDs" }), { target: { value: "4" } });
    fireEvent.keyDown(settings, { key: "ArrowRight" });
    const preview = screen.getByRole("tab", { name: "Execution preview" });
    expect(preview).toHaveAttribute("aria-selected", "true");
    expect(preview).toHaveFocus();
    expect(screen.getByText(/Execution preview unavailable/)).toBeInTheDocument();
    fireEvent.keyDown(preview, { key: "Home" });
    expect(screen.getByRole("textbox", { name: "MUX IDs" })).toHaveValue("4");
  });

  it("shows the exact manual rounds and hides target overrides", () => {
    const onConfirm = vi.fn();
    render(
      <FlowExecuteConfirmModal
        {...props}
        disabledReason={null}
        onConfirm={onConfirm}
        targetModes={[]}
        plan={manualPlan()}
      />,
    );
    expect(screen.queryByRole("textbox", { name: "MUX IDs" })).not.toBeInTheDocument();
    expect(screen.getByText("This workflow runs manual rounds.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Execution preview" }));
    const rows = screen.getAllByRole("row");
    expect(rows.map((row) => row.textContent)).toEqual([
      "RoundQubits, in parallel",
      "10, 8",
      "21, 9",
    ]);
    expect(screen.getByText("Manual rounds · user-defined")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Execute" }));
    expect(onConfirm).toHaveBeenCalledWith(undefined);
  });

  it("disables execution for invalid manual rounds and links to the problems", () => {
    const onConfirm = vi.fn();
    render(
      <FlowExecuteConfirmModal
        {...props}
        disabledReason={null}
        onConfirm={onConfirm}
        targetModes={[]}
        plan={manualPlan("invalid")}
      />,
    );
    const execute = screen.getByRole("button", { name: "Execute" });
    expect(execute).toBeDisabled();
    expect(execute).toHaveAccessibleDescription(/Manual rounds in this workflow cannot run/);
    fireEvent.click(screen.getByRole("button", { name: "Show problems" }));
    expect(screen.getByRole("tab", { name: /Execution preview/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByText("Round 2 (1, 9): qubits share MUX 0")).toBeInTheDocument();
    fireEvent.click(execute);
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("explains an unresolved plan without blocking execution", () => {
    render(
      <FlowExecuteConfirmModal
        {...props}
        disabledReason={null}
        plan={manualPlan("unresolved")}
        hasUnsavedChanges
      />,
    );
    fireEvent.click(screen.getByRole("tab", { name: "Execution preview" }));
    expect(
      screen.getByText(
        /Cannot resolve the steps before execution: the entrypoint calls helper\(\)/,
      ),
    ).toBeInTheDocument();
    expect(screen.getAllByText(/unsaved changes/).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Execute" })).toBeEnabled();
  });

  it("shows loading and stale states", () => {
    const { rerender } = render(
      <FlowExecuteConfirmModal {...props} disabledReason={null} plan={{ status: "loading" }} />,
    );
    fireEvent.click(screen.getByRole("tab", { name: "Execution preview" }));
    expect(screen.getByText("Reading the saved workflow…")).toBeInTheDocument();
    rerender(
      <FlowExecuteConfirmModal {...props} disabledReason={null} plan={{ status: "stale" }} />,
    );
    expect(screen.getByText(/saved workflow changed after this page loaded/)).toBeInTheDocument();
  });
});

describe("FlowExecuteConfirmModal Agent Triage", () => {
  afterEach(resetFeatures);

  it("is not offered when the Agent is disabled", () => {
    render(<FlowExecuteConfirmModal {...props} disabledReason={null} />);
    expect(screen.queryByRole("checkbox", { name: "Enable post-run Agent Triage" })).toBeNull();
  });

  it("is off by default and submits nothing until enabled", () => {
    const onConfirm = vi.fn();
    render(
      <FlowExecuteConfirmModal
        {...props}
        agentEnabled
        disabledReason={null}
        onConfirm={onConfirm}
      />,
    );
    expect(
      screen.getByRole("checkbox", { name: "Enable post-run Agent Triage" }),
    ).not.toBeChecked();
    expect(screen.queryByRole("radiogroup", { name: "Triage mode" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Execute" }));
    expect(onConfirm).toHaveBeenCalledWith(undefined);
  });

  it("submits the read-only mode once enabled", () => {
    const onConfirm = vi.fn();
    render(
      <FlowExecuteConfirmModal
        {...props}
        agentEnabled
        disabledReason={null}
        onConfirm={onConfirm}
      />,
    );
    fireEvent.click(screen.getByRole("checkbox", { name: "Enable post-run Agent Triage" }));
    expect(screen.getByRole("radio", { name: /Triage & Reanalyze \(read-only\)/ })).toBeChecked();
    expect(screen.queryByLabelText("Max retries per qubit")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Execute" }));
    expect(onConfirm).toHaveBeenCalledWith(undefined, { enabled: true, mode: "triage_only" });
  });

  it("submits auto-recover with its retry bound alongside a target override", async () => {
    const onConfirm = vi.fn();
    render(
      <FlowExecuteConfirmModal
        {...props}
        agentEnabled
        disabledReason={null}
        onConfirm={onConfirm}
      />,
    );
    fireEvent.click(screen.getByRole("checkbox", { name: "Enable post-run Agent Triage" }));
    fireEvent.click(screen.getByRole("radio", { name: /Triage & Auto-Recover/ }));
    fireEvent.change(screen.getByLabelText("Max retries per qubit"), { target: { value: "2" } });
    fireEvent.change(screen.getByRole("textbox", { name: "MUX IDs" }), {
      target: { value: "3" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Execute" }));
    await waitFor(() =>
      expect(onConfirm).toHaveBeenCalledWith(
        { mux_ids: [3], exclude_qids: [] },
        { enabled: true, mode: "auto_recover", max_retries_per_qubit: 2 },
      ),
    );
  });

  it("cannot be enabled on a server without the Agent Runtime", async () => {
    const onConfirm = vi.fn();
    const modal = (
      <FlowExecuteConfirmModal
        {...props}
        agentEnabled
        disabledReason={null}
        onConfirm={onConfirm}
      />
    );
    const { rerender } = render(modal);
    // Chosen before the server's answer arrived.
    fireEvent.click(screen.getByRole("checkbox", { name: "Enable post-run Agent Triage" }));
    setFeatureUnavailable("agent_runtime", "Docker Compose only.");
    rerender(cloneElement(modal));

    const toggle = screen.getByRole("checkbox", { name: "Enable post-run Agent Triage" });
    expect(toggle).toBeDisabled();
    expect(toggle).not.toBeChecked();
    expect(toggle).toHaveAccessibleDescription("Docker Compose only.");
    expect(screen.queryByRole("radiogroup", { name: "Triage mode" })).toBeNull();
    await expectNoA11yViolations(screen.getByRole("dialog"));
    fireEvent.click(screen.getByRole("button", { name: "Execute" }));
    expect(onConfirm).toHaveBeenCalledWith(undefined);
  });

  it("cannot be enabled for a workflow without a chip", () => {
    const onConfirm = vi.fn();
    render(
      <FlowExecuteConfirmModal
        {...props}
        chipId=""
        agentEnabled
        disabledReason={null}
        onConfirm={onConfirm}
      />,
    );
    const toggle = screen.getByRole("checkbox", { name: "Enable post-run Agent Triage" });
    expect(toggle).toBeDisabled();
    expect(toggle).toHaveAccessibleDescription("Triage needs a chip; this workflow names none.");
  });
});
