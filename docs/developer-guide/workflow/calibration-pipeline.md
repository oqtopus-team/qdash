# Calibration Pipeline Spec

A version 3 pipeline spec selects targets and ordered task calls without Python source.

```json
{
  "spec_version": 3,
  "name": "coherence",
  "targets": {"qids": ["0"]},
  "steps": [{
    "type": "OneQubit",
    "step_id": "coherence",
    "tasks": [{"name": "CheckT1", "update_calibration_parameters": false}]
  }]
}
```

The selected chip must already have the task's required calibration. Specs cannot reference code.
Calls use the same settings and identity rules as [Python task calls](./task-calls.md).

The spec's `name` is optional and separate from the calibration session's name. When supplied,
it prefixes each step's execution name as `<name>_<step name>`; when omitted, the execution
uses the step name alone. A calibration step's name is its `step_id`. The execution list appends the execution ID to this name.
Tags combine the spec's tags and the execute request's tags; `pipeline` is not added automatically.

## Endpoints

| Endpoint | Access | Purpose |
| --- | --- | --- |
| `GET /calibration-pipelines/catalog` | Read | Supported steps, tasks, modes, and spec schema |
| `POST /calibration-pipelines/validate` | Read | Problems, warnings, and resolved plan |
| `POST /calibration-pipelines/execute` | Edit | Validate and dispatch to the system worker |
| `POST /calibration-pipelines/plans` | Edit | Validate and save an immutable proposal |
| `GET /calibration-pipelines/plans/{plan_id}` | Edit, creator | Read the stored preview, including its expiry status |
| `POST /calibration-pipelines/plans/{plan_id}/execute` | Edit, creator | Recheck and dispatch the approved proposal |

Validation returns `valid: false` with paths into the spec. Execute rejects invalid specs with
422 and missing worker registration with 503. Validation's `plan_digest` identifies the spec;
task invocations carry a separate worker-resolved plan digest.

Execute records intent before launch and joins the supplied calibration session or creates an
automatic one. Reusing `idempotency_key` replays the recorded request; omitting it starts new work.
For unknown dispatch outcomes and audit fields, see
[Calibration Sessions](../agent/calibration-sessions.md).

## Stored plans

Plan creation requires `chip_id`, `spec`, and an `idempotency_key`; `backend_name` is optional.
It validates and saves at most 256 KiB of submitted spec without creating a run, session, or
hardware reservation. It materializes and validates `BringUp`'s default task list, so it can
reject a spec that `/validate` accepts with omitted `BringUp` tasks. On topology-backed chips, selected MUXes with
non-excluded qubits need wiring; missing wiring returns 422. Plan creation and fresh execution
also reject expanded MUX qubits without a record on the chip. Add the missing record or list
that member in `targets.exclude_qids`; an excluded member does not need a database record.
The preview includes
resolved calls, initial MUX-expanded qubits, defaults, warnings, and a versioned SHA-256
`review_digest`. This differs from the spec's `plan_digest` and the worker's invocation digest.

Plans belong to their creator in one project and expire after 24 hours. GET can display an
expired plan; new execution and creation-key replay return 410 after expiry. A new plan needs a
new creation key and ID. Repeating an unexpired creation request with the same key returns the
same plan; changing its payload returns 409. TTL cleanup removes plans seven days after expiry.
Creation-key deduplication lasts only while the plan is stored. After cleanup, reusing a key
can create a new ID; it never revives the old approval.

Reference execution requires `chip_id` and `expected_review_digest` from the reviewed plan.
The API revalidates the stored definition and compares its resolved content before dispatch.
It refuses changed content with 409 and invalid inputs with 422. For the new plan endpoints,
422 responses carry `detail` as a body-validation error list, an object with `message` and
`problems`, or a domain-error string; clients must handle all three shapes. The worker compares the
approved content against its actual steps, expanded initial targets, and run settings before
resource acquisition. Filters still select later targets from measured results. Calibration
values, scientific defaults inside task code, task code, and hardware state are not frozen.

Use matching API and worker releases for this contract. Restart the upgraded worker so it
registers a deployment whose `approved_plan` parameter advertises
`x-qdash-approved-plan-contract: 1`. Missing or incompatible schemas return 503 before a new run
is admitted; QDash checks again immediately before dispatch. Existing spec execution remains
available. This checks the registered contract, not the code actually running on a worker;
do not leave old workers serving the same deployment.

Execution idempotency is separate from creation idempotency. Reuse the launch key to recover the
same recorded request: an already dispatched run can replay even after plan cleanup. An unknown
dispatch outcome requires reconciliation, not a new launch key. Each new execution still needs
its own authority. SDK calls do not provide the interactive approval of Agent or pi CLI.
Run records retain `plan_id`, `review_digest`, and `approved_plan` for audit after plan deletion.
Calibration session reads of a run (`GET /calibration-sessions/{calibration_session_id}` and its
`runs/{run_id}`) return `plan_id` and `review_digest`, which are null for a run started from a spec.
See [Code Mode and approval](../agent/calibration-design.md#preserve-the-proposal-through-approval-and-execution).

### Older spec versions

QDash reads only `spec_version: 3` and converts nothing. A missing `spec_version` (version 1),
version 2, or a removed step type fails validation with one problem per offending path, such as
`spec_version` or `steps[0]`, plus a final `spec_version` problem describing every version 3
change. The worker rejects a queued older spec with the same message
(`UnsupportedPipelineSpecError`). Rewrite the spec as described in
[Migrating from version 2](#migrating-from-version-2) and resubmit it.

### Preflight checks

Validation checks task availability and type, settings, topology, step references, and manual
rounds before dispatch. It also checks required qubit inputs and readout-duration compatibility,
allowing for earlier calls that publish required outputs. Overrides do not satisfy a missing
required database input. Coupling-input completeness is not checked by this preflight.
Unavailable task catalogs or unsupported Qubex topology fail validation rather than bypassing it.

## Steps

| Kind | Types |
| --- | --- |
| Configuration | `ConfigureAll` |
| One-qubit calibration | `BringUp`, `OneQubit` |
| Filtering | `FilterByStatus`, `FilterByMetric` |
| Two-qubit scheduling | `GenerateCRSchedule` |
| Two-qubit calibration | `TwoQubit` |

`OneQubit` and `TwoQubit` run exactly the task calls listed in their required `tasks`, in order,
on every target. Only `BringUp` has a default task list (`BRINGUP_TASKS`). Calibration steps
need unique `step_id` values matching `^[a-z][a-z0-9_]{0,63}$`; an omitted ID defaults to
`one_qubit`, `two_qubit`, or `bringup`, so set it when a pipeline runs the same type twice.
To configure each qubit before its tasks, put a `{"name": "Configure"}` call first in `tasks`.
`continue_on_failure` keeps a target's later calls running after one fails.

The first `OneQubit` step runs on the pipeline targets. After a filter or an earlier `OneQubit`
or `BringUp` step, it runs on the current candidate qubits. `TwoQubit` runs on the candidate
couplings. `ConfigureAll` uses step-level `mux_ids` when set, otherwise target-derived MUX IDs;
either overrides `call.run.mux_ids`. Define per-task settings on each `TaskCall`; see
[Task Calls](./task-calls.md).

### Standard task lists

`qdash.datamodel.calibration_pipeline` defines the standard call sequences, and
`qdash.workflow.service.tasks` re-exports them. Pass one as a step's `tasks`, or copy its calls
into a JSON spec; the catalog lists the tasks a chip supports.

| List | Calls |
| --- | --- |
| `BRINGUP_TASKS` | Resonator and qubit spectroscopy, control amplitude, adaptive chevron |
| `CHECK_1Q_TASKS` | `CheckRabi`, `CreateHPIPulse`, `CreatePIPulse` |
| `FULL_1Q_TASKS_AFTER_CHECK` | Rabi, HPI/PI and DRAG pulses, readout classification, T1, T2 echo, coherence limit, RB, X90 interleaved RB |
| `FULL_1Q_TASKS` | `CHECK_1Q_TASKS` then `FULL_1Q_TASKS_AFTER_CHECK`, with call IDs for the repeated tasks |
| `FULL_2Q_TASKS` | Cross resonance, ZX90, Bell state and tomography, 2Q coherence limit, ZX90 interleaved RB |

### Execution Modes

`OneQubit` uses `parallel_by_round` by default, or `parallel_by_mux`, `sequential`,
`simultaneous_spectroscopy`, or `manual`. `BringUp` uses `parallel_by_mux` by default and has no
`manual` mode. `TwoQubit` uses `automatic` by default: it runs an earlier `GenerateCRSchedule`
schedule or groups the candidates itself, at most `max_parallel_ops` pairs (1 to 100, default 10)
per group. `manual` runs the step's `rounds` exactly as written: qubit IDs for `OneQubit`,
directed `[control, target]` pairs for `TwoQubit`. Manual mode requires rounds; rounds without
manual mode and `max_parallel_ops` with manual mode are invalid. See the
[scheduler](../architecture/one-qubit-scheduler.md#manual-rounds) and
[Manual Execution Rounds](../../user-guide/manual-execution-rounds.md).

### Filters

`FilterByStatus` and `FilterByMetric` read an earlier `OneQubit` or `BringUp` step: the one named
by `step`, or the latest one before the filter when `step` is omitted. At least one must precede
the filter. `call_id`, with or without `step`, reads that one call, which must exist in the step.
A failed or missing referenced call removes the target; no earlier success substitutes for it.
`FilterByMetric` keeps qubits whose `metric >= threshold`.

With `call_id`, `metric` names an output parameter of that call. Without it, `metric` must be a
step-level metric, and only `BringUp` derives any: `readout_frequency`, `readout_amplitude`,
`coarse_qubit_frequency`, and `qubit_frequency`. A `OneQubit` metric filter therefore always
sets `call_id`:

```json
{"type": "FilterByMetric", "call_id": "X90InterleavedRandomizedBenchmarking",
 "metric": "x90_gate_fidelity", "threshold": 0.9}
```

### Migrating from version 2

Set `spec_version` to 3 and apply these replacements; validation names each one still missing.

| Version 2 | Version 3 |
| --- | --- |
| `OneQubitCheck` | `OneQubit` with `step_id: "one_qubit_check"` and `CHECK_1Q_TASKS` |
| `OneQubitFineTune` | `OneQubit` with `step_id: "one_qubit_fine_tune"` and `FULL_1Q_TASKS_AFTER_CHECK` |
| `CustomOneQubit` | `OneQubit` with the same `tasks` |
| `TwoQubitCalibration` | `TwoQubit` with `step_id: "two_qubit_calibration"` and `FULL_2Q_TASKS` |
| `CustomTwoQubit` | `TwoQubit` with the same `tasks` |
| `step_name` | `step_id` |
| `configure: true` | A `{"name": "Configure"}` call first in `tasks` |

Keep the former default `step_id` only when a filter or reader refers to it. The removed one-qubit
steps derived step-level metrics; a `FilterByMetric` that read one now sets `call_id` and an
output parameter:

| Former metric | `call_id` | `metric` |
| --- | --- | --- |
| `x90_fidelity` | `X90InterleavedRandomizedBenchmarking` | `x90_gate_fidelity` |
| `rb_fidelity` | `RandomizedBenchmarking` | `fidelity` |
| `t1_average` | `CheckT1Average` | `t1_average` |
| `t2_echo_average` | `CheckT2EchoAverage` | `t2_echo_average` |
| `one_qubit_gate_coherence_limit` | `Check1QGateCoherenceLimit` | `one_qubit_gate_coherence_limit` |

`TwoQubitCalibration` also derived per-coupling metrics, and `TwoQubit` derives none. Read
the same values as call outputs. In a workflow, `result.steps` maps each step's `step_id` to its
result, so
`result.steps["two_qubit_calibration"].get_coupling("0-1").call_metric(
"ZX90InterleavedRandomizedBenchmarking", "zx90_gate_fidelity")` returns the former
`zx90_fidelity` of coupling `0-1`:

| Former metric | `call_id` | Output parameter |
| --- | --- | --- |
| `zx90_fidelity` | `ZX90InterleavedRandomizedBenchmarking` | `zx90_gate_fidelity` |
| `bell_fidelity` | `CheckBellState` | `bell_fidelity` |
| `two_qubit_gate_coherence_limit` | `Check2QGateCoherenceLimit` | `two_qubit_gate_coherence_limit` |

The `call_id` defaults to the task name; use the call's own `call_id` when the step runs the
task more than once.

A filter without `step` now also reads a `BringUp` step and no longer skips `OneQubit` steps
that replaced custom steps. A former `OneQubitCheck` always ran on the pipeline targets; a
`OneQubit` after a filter or another one-qubit step runs on the candidates.

## Following a run

Every reached step creates an execution, including filters and schedule generation. Execution
details expose the whole `pipeline`, with `key` identifying each step occurrence and `transform`
carrying a transform's recorded outcome. Measurements retain task counts and figures. Use the
aggregate rather than treating completion of the first step as completion of the run.

`pending` means the run may still reach the step; `skipped` means it ended without reaching it.
`not_recorded` identifies transforms in old runs that did not record them. It does not imply
success or failure. Transform execution status comes from its own record, not from an empty
task list. Existing history is not backfilled.

## Where the pieces live

- `src/qdash/datamodel/calibration_pipeline.py`: schema, catalog, task lists, validation
- `src/qdash/datamodel/task_call.py`: shared calls
- `src/qdash/workflow/service/pipeline_flow.py`: worker flow
- `src/qdash/workflow/service/steps/`: runtime steps and filters

Test API validation and workflow execution with `task test-api` and `task test-workflow`.
