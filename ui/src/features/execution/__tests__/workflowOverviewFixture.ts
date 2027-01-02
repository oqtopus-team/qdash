import type { WorkflowOverviewSegment, WorkflowOverviewStep, WorkflowRunOverview } from "@/schemas";

function step(
  fields: Partial<WorkflowOverviewStep> & Pick<WorkflowOverviewStep, "index" | "key">,
): WorkflowOverviewStep {
  return {
    name: fields.key,
    step_type: "OneQubit",
    kind: "calibration",
    barrier_mode: "none",
    status: "pending",
    call_ids: [],
    task_names: [],
    ...fields,
  };
}

/**
 * A run in its second calibration segment: configure_all | coarse → filter_by_t1 → sync → fine |
 * zx90 → rb | park. `sync` is a `Barrier()`, `zx90` picks its couplings from every earlier result,
 * and `rb` and the last barrier have not started.
 */
export function workflowOverviewFixture(): WorkflowRunOverview {
  const segments: WorkflowOverviewSegment[] = [
    {
      segment_id: "configure_all",
      kind: "barrier",
      barrier_reason: "hardware_mode",
      execution_id: "exec-0",
      status: "completed",
      steps: [
        step({
          index: 1,
          key: "configure_all",
          step_type: "ConfigureAll",
          kind: "barrier",
          barrier_mode: "hardware_mode",
          status: "completed",
        }),
      ],
      backend_change: { backend: "qubex", configuration_mode: "ge-ef-cr" },
    },
    {
      segment_id: "segment-1",
      kind: "calibration",
      barrier_reason: "none",
      execution_id: "exec-1",
      status: "completed",
      steps: [
        step({
          index: 2,
          key: "coarse",
          status: "completed",
          task_names: ["CheckRabi", "CheckT1"],
          target_plan: {
            planner: "identity",
            selected_count: 14,
            sample_selected: ["0", "1"],
            excluded_count: 2,
            excluded_reasons: { "no resonator": 2 },
          },
        }),
        step({
          index: 3,
          key: "filter_by_t1",
          step_type: "FilterByMetric",
          kind: "filter",
          status: "completed",
          condition: {
            kind: "metric",
            source_key: "coarse",
            source_call_id: "CheckT1",
            metric: "t1",
            threshold: 20,
          },
          filter_result: {
            input_count: 14,
            eligible_count: 12,
            excluded_count: 2,
            pending_count: 0,
            excluded: [
              { target: "3", reason: "t1 was 12.5, below 20" },
              { target: "9", reason: "CheckT1 failed" },
            ],
          },
        }),
        step({
          index: 4,
          key: "sync",
          step_type: "Barrier",
          kind: "barrier",
          barrier_mode: "explicit",
          status: "completed",
        }),
        step({ index: 5, key: "fine", status: "completed", task_names: ["CheckRamsey"] }),
      ],
      skipped_runs: { excluded: 2, after_failure: 1 },
    },
    {
      segment_id: "segment-2",
      kind: "calibration",
      barrier_reason: "none",
      boundary: "planning",
      execution_id: "exec-2",
      status: "running",
      steps: [
        step({
          index: 6,
          key: "zx90",
          step_type: "TwoQubit",
          status: "running",
          task_names: ["CreateZX90"],
          task_total: 12,
          task_completed: 8,
          task_failed: 1,
          task_running: 3,
        }),
        step({ index: 7, key: "rb", task_names: ["RandomizedBenchmarking"] }),
      ],
    },
    {
      segment_id: "park",
      kind: "barrier",
      barrier_reason: "hardware_mode",
      status: "pending",
      steps: [
        step({
          index: 8,
          key: "park",
          step_type: "ConfigureAll",
          kind: "barrier",
          barrier_mode: "hardware_mode",
        }),
      ],
    },
  ];
  return {
    spec_digest: "sha256:abc",
    segments,
    edges: [
      {
        from_key: "configure_all",
        to_key: "coarse",
        reason: "hardware_mode",
        is_global_barrier: true,
      },
      { from_key: "coarse", to_key: "filter_by_t1", reason: "order", is_global_barrier: false },
      {
        from_key: "coarse",
        to_key: "filter_by_t1",
        reason: "conditional",
        is_global_barrier: false,
      },
      {
        from_key: "filter_by_t1",
        to_key: "sync",
        reason: "explicit_barrier",
        is_global_barrier: true,
      },
      { from_key: "sync", to_key: "fine", reason: "explicit_barrier", is_global_barrier: true },
      { from_key: "fine", to_key: "zx90", reason: "planning", is_global_barrier: true },
      { from_key: "zx90", to_key: "rb", reason: "order", is_global_barrier: false },
      { from_key: "rb", to_key: "park", reason: "order", is_global_barrier: true },
    ],
  };
}

/** Two `session.run()` calls of one Python flow, which repeat their step keys and segment IDs. */
/** The same run, split where the next step runs on another scheduling policy. */
export function policySplitOverviewFixture(): WorkflowRunOverview {
  const { segments, edges } = workflowOverviewFixture();
  return {
    segments: segments.map((segment) =>
      segment.boundary ? { ...segment, boundary: "policy", scheduling_policy: "round" } : segment,
    ),
    edges: edges.map((edge) => (edge.reason === "planning" ? { ...edge, reason: "policy" } : edge)),
  };
}

export function twoCallOverviewFixture(): WorkflowRunOverview {
  const calls = [1, 2].map((call) => {
    const id = (name: string) => `call-${call}:${name}`;
    return {
      segments: [
        {
          segment_id: id("segment-1"),
          call_index: call,
          kind: "calibration",
          barrier_reason: "none",
          execution_id: `exec-${call}`,
          status: call === 1 ? "failed" : "running",
          steps: [
            step({ index: 1, key: id("rabi"), name: "rabi", status: "running" }),
            step({ index: 2, key: id("t1"), name: "t1" }),
            step({
              index: 3,
              key: id("filter_by_t1"),
              name: "filter_by_t1",
              step_type: "FilterByStatus",
              kind: "filter",
              condition: { kind: "status", source_key: id("rabi") },
            }),
          ],
        },
        {
          segment_id: id("park"),
          call_index: call,
          kind: "barrier",
          barrier_reason: "hardware_mode",
          status: call === 1 ? "skipped" : "pending",
          steps: [
            step({
              index: 4,
              key: id("park"),
              name: "park",
              status: call === 1 ? "skipped" : "pending",
              step_type: "ConfigureAll",
              kind: "barrier",
              barrier_mode: "hardware_mode",
            }),
          ],
        },
      ] satisfies WorkflowOverviewSegment[],
      edges: [
        { from_key: id("rabi"), to_key: id("t1"), reason: "order", is_global_barrier: false },
        {
          from_key: id("t1"),
          to_key: id("filter_by_t1"),
          reason: "order",
          is_global_barrier: false,
        },
        {
          from_key: id("rabi"),
          to_key: id("filter_by_t1"),
          reason: "conditional",
          is_global_barrier: false,
        },
        {
          from_key: id("filter_by_t1"),
          to_key: id("park"),
          reason: "order",
          is_global_barrier: true,
        },
      ] satisfies WorkflowRunOverview["edges"],
    };
  });
  return {
    segments: calls.flatMap(({ segments }) => segments),
    edges: calls.flatMap(({ edges }) => edges),
  };
}

/** The run with a hardware-mode barrier whose execution completed although one of its tasks failed. */
export function failedBarrierOverviewFixture(): WorkflowRunOverview {
  const overview = workflowOverviewFixture();
  const [{ steps }] = overview.segments;
  steps[0] = { ...steps[0], status: "failed", task_total: 2, task_completed: 1, task_failed: 1 };
  return overview;
}
