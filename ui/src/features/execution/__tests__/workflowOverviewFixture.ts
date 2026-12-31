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
 * A run in its second calibration segment: configure_all | coarse → fine | filter_by_t1 |
 * coherence → rb, all started but `rb` and the last barrier.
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
        step({ index: 3, key: "fine", status: "completed", task_names: ["CheckRamsey"] }),
      ],
    },
    {
      segment_id: "filter_by_t1",
      kind: "barrier",
      barrier_reason: "transform",
      execution_id: "exec-2",
      status: "completed",
      steps: [
        step({
          index: 4,
          key: "filter_by_t1",
          step_type: "FilterByMetric",
          kind: "transform",
          barrier_mode: "transform",
          status: "completed",
        }),
      ],
      filter_delta: { before_count: 14, after_count: 12, removed_count: 2, summary: "t1 above 20" },
    },
    {
      segment_id: "segment-2",
      kind: "calibration",
      barrier_reason: "none",
      execution_id: "exec-3",
      status: "running",
      steps: [
        step({ index: 5, key: "coherence", status: "running", task_names: ["CheckT2Echo"] }),
        step({ index: 6, key: "rb", task_names: ["RandomizedBenchmarking"] }),
      ],
    },
    {
      segment_id: "cr_schedule",
      kind: "barrier",
      barrier_reason: "transform",
      status: "pending",
      steps: [
        step({
          index: 7,
          key: "cr_schedule",
          step_type: "GenerateCRSchedule",
          kind: "transform",
          barrier_mode: "transform",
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
      { from_key: "coarse", to_key: "fine", reason: "order", is_global_barrier: false },
      { from_key: "fine", to_key: "filter_by_t1", reason: "order", is_global_barrier: true },
      {
        from_key: "fine",
        to_key: "filter_by_t1",
        reason: "transform_input",
        is_global_barrier: true,
      },
      { from_key: "filter_by_t1", to_key: "coherence", reason: "order", is_global_barrier: true },
      { from_key: "coherence", to_key: "rb", reason: "order", is_global_barrier: false },
      { from_key: "rb", to_key: "cr_schedule", reason: "order", is_global_barrier: true },
    ],
  };
}
