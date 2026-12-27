import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ApprovalCard } from "../ChatInteractionCards";
import { CalibrationSpecPreview, isCalibrationSpec } from "../CalibrationSpecPreview";

const validate = vi.fn();
vi.mock("@/client/calibration-run/calibration-run", () => ({
  validateCalibrationSpec: (...args: unknown[]) => validate(...args),
}));

afterEach(() => {
  cleanup();
  validate.mockReset();
});

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const CHECK_TASKS = [
  "CheckRabi",
  "CheckRabi",
  "CreateHPIPulse",
  "CheckHPIPulse",
  "CheckRabi",
  "CreateHPIPulse",
  "CheckHPIPulse",
  "CheckT1",
  "CheckT2Echo",
  "CheckRamsey",
];

const SPEC = {
  spec_version: 3,
  name: "coarse-then-coherence",
  targets: { qids: ["0", "1"] },
  steps: [
    {
      type: "OneQubit",
      step_id: "one_qubit_check",
      execution_mode: "parallel_by_mux",
      tasks: CHECK_TASKS.map((name, i) => ({ name, call_id: `${name}_${i}` })),
    },
    { type: "FilterByStatus" },
    {
      type: "OneQubit",
      step_id: "coherence",
      tasks: [{ name: "CheckT1" }, { name: "CheckT2Echo" }],
    },
  ],
};

const call = (name: string, callId = name) => ({
  call_id: callId,
  name,
  on_failure: "stop",
  settings: { run: {}, input: {} },
});

const RESOLVED = {
  valid: true,
  problems: [],
  backend_name: "qubex",
  task_run_count: 12,
  steps: [
    {
      index: 1,
      type: "OneQubit",
      name: "one_qubit_check",
      kind: "calibration",
      tasks: CHECK_TASKS,
    },
    { index: 2, type: "FilterByStatus", name: "filter_by_status", kind: "transform", tasks: [] },
    {
      index: 3,
      type: "OneQubit",
      name: "coherence",
      kind: "calibration",
      tasks: ["CheckT1", "CheckT2Echo"],
      calls: [call("CheckT1"), call("CheckT2Echo")],
    },
  ],
};

const REPEATED = {
  ...RESOLVED,
  task_run_count: 2,
  steps: [
    {
      index: 1,
      type: "OneQubit",
      name: "ramsey",
      step_id: "ramsey",
      kind: "calibration",
      tasks: ["CheckRamsey", "CheckRamsey"],
      calls: [call("CheckRamsey", "ramsey_coarse"), call("CheckRamsey", "ramsey_fine")],
    },
    {
      index: 2,
      type: "FilterByMetric",
      name: "filter_by_t2_star",
      kind: "transform",
      tasks: [],
      calls: [],
      reference: { step: "ramsey", call_id: "ramsey_fine" },
    },
  ],
};

describe("isCalibrationSpec", () => {
  it("recognises a steps list of typed steps and nothing else", () => {
    expect(isCalibrationSpec(SPEC)).toBe(true);
    expect(isCalibrationSpec({ steps: [] })).toBe(false);
    expect(isCalibrationSpec({ steps: [{ tasks: [] }] })).toBe(false);
    expect(isCalibrationSpec("steps")).toBe(false);
    expect(isCalibrationSpec(null)).toBe(false);
  });
});

describe("CalibrationSpecPreview", () => {
  it("shows the spec as written while QDash checks it, then the resolved tasks", async () => {
    let resolve!: (value: unknown) => void;
    validate.mockReturnValue(new Promise((r) => (resolve = r)));
    wrap(<CalibrationSpecPreview chipId="64Qv3" spec={SPEC} />);

    expect(screen.getByText(/Calibration spec · coarse-then-coherence/)).toBeTruthy();
    expect(screen.getByText(/Qubits 0, 1/)).toBeTruthy();
    expect(screen.getByText("Checking…")).toBeTruthy();
    expect(screen.getByText("one_qubit_check")).toBeTruthy();
    expect(screen.getByText("coherence")).toBeTruthy();
    // Before validation each call shows the call id it was written with.
    expect(screen.getByText(/· CheckRabi_0/)).toBeTruthy();
    expect(validate).toHaveBeenCalledWith({ chip_id: "64Qv3", spec: SPEC });

    resolve({ data: RESOLVED });
    await waitFor(() => expect(screen.getByText(/Ready · 12 task calls/)).toBeTruthy());
    expect(screen.getByText("one_qubit_check")).toBeTruthy();
    expect(screen.queryByText(/· CheckRabi_0/)).toBeNull();
    // Ten tasks: eight shown, the rest behind "+2 more".
    expect(screen.getAllByText("CheckRabi")).toHaveLength(3);
    fireEvent.click(screen.getByRole("button", { name: "+2 more" }));
    expect(screen.getAllByText("CheckT2Echo")).toHaveLength(2);
  });

  it("shows each call of a repeated task with its call id and what a filter reads", async () => {
    validate.mockResolvedValue({ data: REPEATED });
    wrap(<CalibrationSpecPreview chipId="64Qv3" spec={SPEC} />);

    await waitFor(() => expect(screen.getByText(/Ready · 2 task calls/)).toBeTruthy());
    expect(screen.getAllByText("CheckRamsey")).toHaveLength(2);
    expect(screen.getByText(/· ramsey_coarse/)).toBeTruthy();
    expect(screen.getByText(/· ramsey_fine/)).toBeTruthy();
    expect(screen.getByText(/reads ramsey\.ramsey_fine/)).toBeTruthy();
  });

  it("shows calls as written before validation answers", () => {
    validate.mockReturnValue(new Promise(() => {}));
    wrap(
      <CalibrationSpecPreview
        chipId="64Qv3"
        spec={{
          ...SPEC,
          steps: [
            {
              type: "OneQubit",
              step_id: "ramsey",
              tasks: [
                { name: "CheckRamsey", call_id: "ramsey_coarse" },
                { name: "CheckRamsey", call_id: "ramsey_fine" },
              ],
            },
          ],
        }}
      />,
    );
    expect(screen.getByText(/· ramsey_fine/)).toBeTruthy();
  });

  it("lists warnings separately and keeps the spec ready", async () => {
    validate.mockResolvedValue({
      data: {
        ...RESOLVED,
        warnings: [{ path: "steps[1]", message: "FilterByStatus has no step reference" }],
      },
    });
    wrap(<CalibrationSpecPreview chipId="64Qv3" spec={SPEC} />);

    await waitFor(() => expect(screen.getByText(/Ready · 12 task calls/)).toBeTruthy());
    expect(screen.getByRole("list", { name: "Warnings" })).toBeTruthy();
    expect(screen.getByText(/has no step reference/)).toBeTruthy();
  });

  it("names a step that relies on its default task list until QDash resolves it", () => {
    validate.mockReturnValue(new Promise(() => {}));
    wrap(
      <CalibrationSpecPreview
        chipId="64Qv3"
        spec={{ ...SPEC, steps: [{ type: "ConfigureAll" }] }}
      />,
    );
    expect(screen.getByText("default task list")).toBeTruthy();
  });

  it("lists QDash's rejection of a legacy spec as problems", async () => {
    validate.mockResolvedValue({
      data: {
        valid: false,
        backend_name: "qubex",
        problems: [
          { path: "spec_version", message: "spec_version 2 is no longer accepted" },
          { path: "steps[0]", message: "step type 'OneQubitCheck' was removed in spec_version 3" },
        ],
        steps: [],
      },
    });
    // A removed step type on purpose: the card must show it as written and list the problems.
    wrap(
      <CalibrationSpecPreview
        chipId="64Qv3"
        spec={{ spec_version: 2, steps: [{ type: "OneQubitCheck" }] }}
      />,
    );

    await waitFor(() => expect(screen.getByText("2 problems")).toBeTruthy());
    expect(screen.getByText(/spec_version 2 is no longer accepted/)).toBeTruthy();
    expect(screen.getByText(/'OneQubitCheck' was removed/)).toBeTruthy();
  });

  it("lists problems with their paths", async () => {
    validate.mockResolvedValue({
      data: {
        ...RESOLVED,
        valid: false,
        problems: [{ path: "targets.qids[1]", message: "qubit '1' is not on chip 64Qv3" }],
      },
    });
    wrap(<CalibrationSpecPreview chipId="64Qv3" spec={SPEC} />);

    await waitFor(() => expect(screen.getByText("1 problem")).toBeTruthy());
    expect(screen.getByText("targets.qids[1]")).toBeTruthy();
    expect(screen.getByText(/not on chip 64Qv3/)).toBeTruthy();
  });

  it("falls back to the spec when the check fails or has no chip", async () => {
    validate.mockRejectedValue(new Error("offline"));
    wrap(<CalibrationSpecPreview chipId="64Qv3" spec={SPEC} />);
    await waitFor(() => expect(screen.getByText("Could not check with QDash")).toBeTruthy());
    expect(screen.getByText("coherence")).toBeTruthy();

    cleanup();
    validate.mockClear();
    wrap(<CalibrationSpecPreview chipId={null} spec={SPEC} />);
    expect(screen.getByText(/not checked/)).toBeTruthy();
    expect(validate).not.toHaveBeenCalled();
  });

  it("collapses and expands the step list", async () => {
    validate.mockResolvedValue({ data: RESOLVED });
    wrap(<CalibrationSpecPreview chipId="64Qv3" spec={SPEC} />);
    await waitFor(() => expect(screen.getByText("one_qubit_check")).toBeTruthy());

    fireEvent.click(screen.getByRole("button", { name: /3 steps/ }));
    expect(screen.queryByText("one_qubit_check")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /3 steps/ }));
    expect(screen.getByText("one_qubit_check")).toBeTruthy();
  });
});

describe("ApprovalCard with a calibration spec", () => {
  it("renders the preview instead of the raw spec JSON and keeps the other arguments", async () => {
    validate.mockResolvedValue({ data: RESOLVED });
    const onDecide = vi.fn();
    wrap(
      <ApprovalCard
        approval={{
          id: "call-9",
          tool: "qdash_run_calibration",
          label: "Run calibration",
          args: { chipId: "64Qv3", spec: SPEC },
        }}
        state={{ active: true, onAnswer: vi.fn(), onDecide, onOther: vi.fn() }}
      />,
    );

    expect(screen.getByTestId("calibration-spec-preview")).toBeTruthy();
    expect(screen.getByText("chipId")).toBeTruthy();
    expect(screen.getByText("64Qv3")).toBeTruthy();
    expect(screen.queryByText("spec")).toBeNull();
    expect(validate).toHaveBeenCalledWith({ chip_id: "64Qv3", spec: SPEC });
    await waitFor(() => expect(screen.getByText(/Ready · 12 task calls/)).toBeTruthy());

    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));
    expect(onDecide).toHaveBeenCalledWith("call-9", true, "Approved: Run calibration");
  });
});

const DIGEST = `sha256:v1:${"e".repeat(64)}`;
const STORED = {
  kind: "calibration_pipeline_plan" as const,
  planId: "cpp-1",
  reviewDigest: DIGEST,
  chipId: "64Qv3",
  backendName: "qubex",
  expiresAt: "2026-11-27T00:00:00Z",
  targetQids: ["0", "1", "2", "3"],
  plan: {
    plan_id: "cpp-1",
    spec: { name: "nightly" },
    task_run_count: 2,
    default_run_parameters: { shots: 1024 },
    warnings: [{ path: "steps[1]", message: "probably unintended" }],
    steps: [
      {
        index: 1,
        type: "OneQubit",
        name: "coherence",
        kind: "calibration",
        tasks: ["CheckT1", "CheckT1"],
        calls: [
          {
            call_id: "t1_short",
            name: "CheckT1",
            on_failure: "stop",
            settings: { run: { shots: 2048 } },
          },
          {
            call_id: "t1_long",
            name: "CheckT1",
            on_failure: "continue",
            settings: { run: {}, input: {} },
          },
        ],
      },
      {
        index: 2,
        type: "FilterByStatus",
        name: "filter_by_status",
        kind: "transform",
        tasks: [],
        calls: [],
        reference: { step: "coherence", call_id: "t1_short" },
      },
    ],
  },
};

describe("ApprovalCard with a stored plan", () => {
  it("renders the frozen plan preview and never validates live", () => {
    wrap(
      <ApprovalCard
        approval={{
          id: "call-p",
          tool: "qdash_run_calibration",
          label: "Run calibration",
          args: { chipId: "64Qv3", planId: "cpp-1" },
          preview: STORED,
        }}
        state={{ active: true, onAnswer: vi.fn(), onDecide: vi.fn(), onOther: vi.fn() }}
      />,
    );
    const preview = screen.getByTestId("stored-plan-preview");
    expect(preview.textContent).toContain("Stored plan · nightly");
    expect(preview.textContent).toContain("0, 1, 2, 3");
    expect(preview.textContent).toContain(DIGEST);
    expect(preview.textContent).toContain('{"run":{"shots":2048}}');
    expect(preview.textContent).toContain("on_failure=continue");
    expect(preview.textContent).toContain('{"shots":1024}');
    expect(preview.textContent).toContain("reads coherence.t1_short");
    expect(screen.getByLabelText("Warnings").textContent).toContain("probably unintended");
    // The plan's arguments stay listed; nothing asks QDash.
    expect(screen.getByText("planId")).toBeTruthy();
    expect(screen.queryByTestId("calibration-spec-preview")).toBeNull();
    expect(validate).not.toHaveBeenCalled();
  });

  it("shows manual rounds, filter thresholds, and the full approved spec", () => {
    const spec = {
      spec_version: 3,
      name: "manual",
      targets: { qids: ["0", "1"] },
      steps: [
        {
          type: "OneQubit",
          step_id: "check",
          execution_mode: "manual",
          rounds: [["0"], ["1"]],
          tasks: [{ name: "CheckRabi", call_id: "CheckRabi" }],
        },
        { type: "FilterByMetric", step: "check", metric: "t1", threshold: 12.5, inverse: true },
      ],
    };
    const frozen = JSON.parse(JSON.stringify(spec));
    const preview = {
      ...STORED,
      plan: {
        ...STORED.plan,
        spec,
        steps: [
          {
            index: 1,
            type: "OneQubit",
            name: "check",
            kind: "calibration",
            tasks: ["CheckRabi"],
            calls: [{ call_id: "CheckRabi", name: "CheckRabi", on_failure: "stop", settings: {} }],
          },
          {
            index: 2,
            type: "FilterByMetric",
            name: "filter_by_metric",
            kind: "transform",
            tasks: [],
            calls: [],
            reference: { step: "check", call_id: null },
          },
        ],
      },
    };
    wrap(
      <ApprovalCard
        approval={{
          id: "call-m",
          tool: "qdash_run_calibration",
          label: "Run calibration",
          args: { chipId: "64Qv3", planId: "cpp-1" },
          preview,
        }}
        state={{ active: true, onAnswer: vi.fn(), onDecide: vi.fn(), onOther: vi.fn() }}
      />,
    );
    const [manual, filter] = screen
      .getAllByTestId("stored-plan-step-settings")
      .map((node) => node.textContent);
    expect(manual).toBe('{"step_id":"check","execution_mode":"manual","rounds":[["0"],["1"]]}');
    expect(filter).toBe('{"step":"check","metric":"t1","threshold":12.5,"inverse":true}');
    expect(JSON.parse(screen.getByTestId("stored-plan-spec").textContent ?? "")).toEqual(frozen);
    // Rendering never changes the stored preview.
    expect(preview.plan.spec).toEqual(frozen);
  });

  it("falls back to the argument list for a preview it does not know", () => {
    wrap(
      <ApprovalCard
        approval={{
          id: "call-q",
          tool: "qdash_run_calibration",
          label: "Run calibration",
          args: { chipId: "64Qv3", planId: "cpp-1" },
          preview: { ...STORED, kind: "other" } as unknown as typeof STORED,
        }}
        state={{ active: true, onAnswer: vi.fn(), onDecide: vi.fn(), onOther: vi.fn() }}
      />,
    );
    expect(screen.queryByTestId("stored-plan-preview")).toBeNull();
    expect(screen.getByText("planId")).toBeTruthy();
    expect(validate).not.toHaveBeenCalled();
  });
});
