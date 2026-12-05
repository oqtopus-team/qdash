# Workflow Engine Architecture

The engine executes and records tasks; the service layer owns pipelines and reservations.

## Responsibility Boundaries

| Component | Owns |
| --- | --- |
| `CalibrationSession` | Checked author context and `run(targets, steps)` |
| `ExecutionRuntime` | Pipeline lifecycle, hardware reservations, worker borrowing, and GitHub publication |
| `ExecutionRunner` | Running one Execution's tasks: backend, `TaskContext`, Prefect tasks, and result merging |
| `ExecutionRecord` | One Execution record's state transitions and MongoDB persistence |
| `TaskContext` | In-memory task state and artifacts |
| `TaskExecutor` | Task lifecycle and result persistence |
| Backend | Hardware-specific operations |

Three components share the work of one Execution, from the outside in:

- `ExecutionRuntime` (`service/_internal/runtime/`) runs the pipeline. It reserves hardware
  (the lock) once, lends the Execution and reservation to workers, decides how each Execution
  ends, and publishes chip history and GitHub results when an owned Execution completes.
- `ExecutionRunner` (`engine/runner.py`) runs inside one Execution. The runtime creates one for
  each calibration step, and each worker creates its own; it connects the backend, manages the
  session `TaskContext`, runs each task as a Prefect task, and merges the results back.
- `ExecutionRecord` (`engine/execution/record.py`) is the handle for one Execution document.
  It applies the `start`, `complete`, `fail`, and `cancel` transitions and saves them to MongoDB.
  The runner opens it; a transform step has no runner, so the runtime opens it directly.

## Execution Identity

Execution IDs are project-wide daily sequences, allocated atomically by
`src/qdash/dbmodel/project_execution_counter.py`. Initial allocation starts beyond retained
legacy IDs. Deploy API allocators and workers together with ID creation paused: old chip-local
allocators cannot safely coexist. Existing collisions are not repaired automatically.

## Task Lifecycle

The executor applies any re-execution snapshot and records the running task, preprocesses to
load inputs from the database, applies explicit input overrides and validates the effective
inputs, resolves and records run parameters from those inputs, syncs the inputs into the backend
context, runs hardware, saves raw data, postprocesses, validates outputs, and records results.
`TaskExecutor` delegates snapshot application, input overrides, input validation, and
run-parameter recording to `TaskInputResolver`.
Batch execution skips preprocess and input overrides, invokes one experiment, and distributes its
results to target records. See [Parameter Resolution](./parameter-resolution.md).

<Diagram name="task-lifecycle" caption="Which component writes what during each TaskExecutor phase, and where it lands. Execution state is saved separately." />

## State and Persistence

Execution and task states have separate managers. `ExecutionRecord.merge_calib_data()` changes
memory only; repositories own durable calibration. `TaskHistoryRecorder` saves history,
`BackendSaver` publishes accepted outputs, and the filesystem saver writes scoped artifacts.
See [Calibration Data Lifecycle](./calibration-data-lifecycle.md).

## Step Records

Every reached step creates one Execution. `ExecutionStep` is the shared authoring definition;
the internal runtime retains calibration and transform categories. Calibration steps use
`owned_execution`; transforms use `transform_execution` to record start, end, status and output
without a backend connection, task records, data directories, chip-history updates or GitHub sync.
The surrounding pipeline retains its hardware reservation across transforms.

A transform's note stores a copied `transform_result`: candidates before and after, filter
exclusions with reasons, or generated CR groups. Exceptions fail the record, cancellation cancels
it, and termination hooks finalize interrupted records. Unreached steps create no Execution.
Existing measurement IDs and artifact references are unchanged. See
[stored step fields](../../reference/database-structure.md#step-execution-metadata).

## Hardware Reservations

The owning `ExecutionRuntime` reserves the union of pipeline scopes before hardware work and
retains it until a terminal path. The persistent CalibrationSession group holds no reservation.
Requests exceeding that scope fail before the backend call. Worker runtimes
borrow the owner execution and reservation; only the owner can release them.

<Diagram name="execution-reservation" caption="The pipeline owner reserves hardware once; workers borrow that reservation, and terminal hooks release it only for the owner." />

## Isolated Workers

`RuntimeSettings` is the run's configuration. `worker_spec()` produces frozen worker settings:
context, parameters, snapshot policy, configuration mode, and pinned MUX mapping are inherited;
GitHub pull/push is disabled. Workers never reread topology during a run.
MUX tasks require a valid pinned mapping and fail before measuring when it is unavailable.

## Cancellation

Owned executions close on success, failure, or cancellation exceptions. For termination signals,
Prefect terminal hooks find executions by flow-run ID, finalize unfinished tasks, and release
reservations. Top-level flows use normal hooks; nested borrowers use `*_keep_lock` hooks.
Reuse this policy instead of duplicating it in templates.

## Add a calibration task

Implement a task under `src/qdash/workflow/calibtasks/`, register it in the backend configuration,
and test input resolution, validation, persistence, and failure handling. Keep hardware calls
in the run phase and publication policy in the engine.

## Document a calibration task

Declare `TaskDocumentation` with a required `description` and optional `when_to_use` and
`prerequisites`. Use literal keyword values; the API parses source without importing it.
Prerequisites explain expected state but do not enforce it: `input_spec` does.
Run `task generate-task-catalog` after editing declarations. Static parsing lives in
`qdash.api.lib.task_catalog` and is tested in `tests/qdash/api/lib/test_task_catalog.py`; catalog
coverage is tested in `tests/scripts/test_generate_task_catalog.py`.

## Add a backend

Add a package under `engine/backend/` that implements `BaseBackend`, and register its
construction in `engine/backend/factory.py`. Express backend-specific behavior through the
`BaseBackend` hooks instead of backend-name branches in the engine:

| Hook | Called by | Default |
| --- | --- | --- |
| `prepare_for_execution(config, task_manager_id)` | `create_backend_for_execution`, before the caller connects | No-op |
| `accepts_task(task)` | `BackendSaver`, to decide whether to persist a task's outputs | `task.backend` is in `supported_task_backends`, or equals `name` when that tuple is empty |
| `create_params_updater(chip_id)` | `BackendSaver`, Qubex params sync, publication, and agent candidate apply | `None`, so no params files are written |
| `save_note(...)`, `update_note(...)` | Execution preparation and `BackendSaver` | No-op |

`QubexBackend` validates the MUX layout and saves the calibration note in
`prepare_for_execution`. `QubexBackend` and `FakeBackend` both accept `qubex` and `fake` tasks and
write Qubex params YAML through `QubexParamsUpdater`. Test connection and supported operations.

## Keep the fake backend in step with qubex

The fake backend runs Qubex task classes against `FakeExperiment`; only `FakeBringUp` is
fake-only. Add supported tasks in `config/app/backend.yaml` and implement missing measurements
in the matching `FakeExperiment` mixin under `engine/backend/fake/fake_qubex/`, reusing Qubex
analysis. Single-qubit pulses are in `calibration.py`; cross-resonance, two-qubit gates, and Bell
states in `cross_resonance.py`, `two_qubit.py`, and `bell_state.py`; measurement, sweeps, and
tomography in `measurement.py`, `sweep.py`, and `tomography.py`; and the remaining experiments in
`benchmarking.py` and `characterization.py`. `simulation.py` assembles `FakeExperiment`, with
device topology in `topology.py` and session stubs in `session.py`.
Fake fault injection is opt-in, scoped, and expires; its rules are covered by
`tests/qdash/workflow/engine/backend/test_fake_faults.py`.

## Source and Tests

Runtime code lives under `src/qdash/workflow/engine/`; run policy is under
`src/qdash/workflow/service/_internal/`. The engine never imports the service layer:
`ExecutionRunner` takes a `GitHubConfigSource` protocol or a `github_pull_fn` callback, and
`ExecutionRuntime` passes its own pull policy as that callback.

| Path | Contents |
| --- | --- |
| `engine/runner.py` | `ExecutionRunner` and `GitHubConfigSource` |
| `engine/execution/record.py` | `ExecutionRecord` |
| `engine/backend/factory.py` | Backend construction from an execution's `BackendSessionConfig` |
| `engine/backend/base.py` | `BaseBackend` contract and lifecycle hooks |
| `engine/backend/qubex/` | `QubexBackend`, Qubex paths, params overlay, `QubexParamsUpdater`, and progress capture |
| `engine/backend/fake/` | `FakeBackend`, fault injection, and the `FakeExperiment` simulator in `fake_qubex/` |
| `engine/task_parameters.py` | Task-parameter validation and `ResolvedTaskInstanceParams` |
| `engine/progress.py` | Task progress plans and backend progress capture |
| `engine/task/executor.py`, `task/input_resolver.py` | `TaskExecutor` and `TaskInputResolver` |
| `_internal/settings.py` | `RuntimeSettings` and `WorkerSpec` |
| `_internal/runtime/runtime.py` | `ExecutionRuntime`, `RuntimeRole`, `RuntimeRepositories`, `borrowed_session` |
| `_internal/runtime/pipeline.py` | Pipeline plan and one Execution per reached step |
| `_internal/runtime/reservation.py`, `topology.py` | Hardware reservation and the pinned MUX mapping |
| `_internal/runtime/task_finalization.py`, `publication.py` | Leftover-task finalization and post-run publication |
| `_internal/runtime/execution_config.py`, `execution_data.py` | Execution construction and calibration-data access |
| `_internal/types.py` | `TypedDict` shapes of call results, plans, and pipeline results |

Import runtime symbols from the `_internal.runtime` package; `ExecutionRuntime` calls its sibling
modules directly. Tests mirror these modules under `tests/qdash/workflow/`, for example
`service/test_runtime_publication.py` and `engine/task/test_input_resolver.py`: test the modules
directly, and test the runtime lifecycle through its public methods with the module collaborators
or `RuntimeRepositories` replaced. `service/test_internal_types.py` checks that the `TypedDict`
shapes resolve with the intended required and optional keys on Python 3.11. Run
`task test-workflow` and, for shared persistence or HTTP changes, the corresponding repository or
API tests. Scheduling is covered by the [1-qubit](../architecture/one-qubit-scheduler.md) and
[CR](../architecture/cr-scheduler.md) guides.
