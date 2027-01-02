# QDash Workflow

This package holds the Prefect workflow engine, calibration tasks, and backends. Follow the
repository-root `AGENTS.md` for shared policies, checks, and commits. Read
[engine architecture](../../../docs/src/content/docs/developer-guide/workflow/engine-architecture.mdx),
[parameter resolution](../../../docs/src/content/docs/developer-guide/workflow/parameter-resolution.mdx), and
[workflow testing](../../../docs/src/content/docs/developer-guide/workflow/testing.mdx) before changing tasks or
the engine.

## Architecture & Directory Map

A calibration goes down four layers. Each one owns a smaller unit of work and never imports the
layer above it:

| Layer | Owns | Defined in |
| --- | --- | --- |
| `CalibrationSession` | The launch: `run(targets, steps)`, called once or more by a flow | `service/calibration_session.py` |
| `CalibrationRuntime` | One run: its Executions (one for each calibration segment or barrier step), hardware reservation, and publication | `service/runtime.py` |
| `ExecutionRunner` | One Execution: the backend connection and its Prefect task runs | `execution/runner.py` |
| `TaskRunner` | One task on a qubit, coupling, or batch: inputs, measurement, results | `execution/task/runner.py` |

System flows (a calibration spec or a single task) enter at `CalibrationRuntime` through
`service/runs.py`, as `CalibrationSession` does.

A run's targets and steps exist only as its `CalibrationSpec`: planning, preflight, notes, and
results read `spec.targets` and `spec.steps` directly. `spec_conversion.build_barrier_step` builds
a runtime barrier (`service/barriers/`) for hardware-mode preflight and when the run reaches a
barrier segment (`ConfigureAll`, a `BringUp` or `OneQubit` in one of the `HARDWARE_BATCH_MODES`, or
`GenerateCRSchedule`); every other step runs on the scheduler. There, a MUX-level task is one
measurement on the MUX's representative and one delegated op for each other selected qubit
(`TaskRun.measured_by`), which runs in its batch; and a filter is one gate per
qubit, decided as soon as that qubit's own results are in, and only a `Barrier` step makes every
op wait for the ones before it. One `Scheduler` runs every scheduled step; a step's scheduling policy
only orders what it is offered and never changes the plan, and a step with another policy than the one
before it starts a segment of its own (`boundary="policy"`). `run_spec` asks the target planners again
only at `boundary="planning"` and after a barrier segment; at a policy boundary it only leaves out what
a filter dropped. Workflows write targets and steps with
`qdash.calibration`, and a runtime `Step` passed to `CalibrationSession.run` is refused.

```text
workflow/
├── service/       execution API: session and flow decorator; and its plumbing: flows/
│                  (system flows), runs.py, spec_conversion.py, spec_runner.py and
│                  worker_factory.py (spec runs), barriers/ (barrier steps),
│                  runtime.py with execution_lifecycle.py, reservation.py, topology.py,
│                  publication.py; round_checks.py
├── core/          pure scheduling, no I/O: operation.py, resources.py, parameters.py,
│                  dependencies.py, conditions.py (filters as per-target gates), plan.py,
│                  crosstalk.py, scheduler.py, policy.py
├── planning/      specs and plugin tasks to core plans: lowering.py, graph.py (segments),
│                  registry.py (target planners, scheduling policies), wiring.py,
│                  pair_planning.py (two-qubit pairs), task_parameters.py
├── execution/     runner.py, record/ (Execution records); session.py, batch_runner.py,
│                  guards.py, freshness.py, retraction.py (the session that runs what core/
│                  admits, and takes back or holds what does not stand);
│                  segment_runner.py; dask_executor.py and prefect_observer.py (worker
│                  processes, Prefect task runs); settings.py (run settings, worker
│                  specs), dask_cluster.py, config.py, call_types.py, call_results.py;
│                  and what they run:
│   ├── task/      inputs/ -> runner.py -> results/, with state/
│   └── barriers/  barrier execution strategies, call runners, and one_qubit_layout/
├── backends/      backend registry, factory, and capability adapters
├── calibtasks/    loader of the tasks that plugins and extra paths provide
└── *.py           worker and Prefect entrypoints
```

`service/` imports `execution/`, `execution/` imports `planning/`, and `planning/` imports `core/`;
`core/` imports none of them (`tests/qdash/workflow/core/test_core_boundary.py`),
`planning/` never imports `execution/`, and `execution/` never imports `service/`
(`tests/infra/test_architecture_boundaries.py`): the service supplies a scheduled run's
worker resources (`service/worker_factory.py`) and a barrier worker's borrowed runtime
(`StepRuntime.worker_session_opener`, which `CalibrationRuntime` provides). `planning/`, `execution/`, and `service/` import
`backends/` and `calibtasks/`; nothing imports back up at run time. The docstring of each package holds its own map.

The entrypoints stay at the root because the CLI, the worker's startup, and stored Prefect
deployments name them by module path: `start_worker.py`, `setup_work_pool.py`, `register_system_flows.py`,
`setup_automations.py`, and `user_flow_storage.py` (the pull step that loads a saved flow).

| To change | Start in |
| --- | --- |
| The options of a step | `src/qdash/datamodel/calibration_spec/` and the SDK's `qdash.calibration` |
| What a barrier step does | `service/barriers/` |
| How a step's targets are grouped, retried, or run in parallel | `service/spec_runner.py`, `execution/barriers/` |
| The reservation, Execution lifecycle, or publication of a run | `service/runtime.py`, `service/execution_lifecycle.py`, `service/reservation.py`, `service/publication.py` |
| How definitions become a spec, and a barrier its runtime step | `service/spec_conversion.py` |
| The order in which ready work starts | `core/policy.py`, and the names and the `wavefront` default in `src/qdash/common/scheduling_policies.py`. Never add a second scheduler or a check to a policy: `Scheduler.dispatch` holds every invariant |
| Which qubits or pairs may run together | `core/` (the scheduler), `planning/registry.py` (target planners), `planning/pair_planning.py`, `execution/barriers/one_qubit_layout/` (`parallel_batch`, `simultaneous_spectroscopy`) |
| Input parameters, overrides, or snapshot re-execution | `execution/task/inputs/` |
| Result validation, saving, history, or provenance | `execution/task/results/` |
| Task status transitions and stored task data | `execution/task/state/` |
| A calibration task or a backend | The plugin that ships it, under `plugins/` |

## Calibration tasks

- The API serves task metadata from the catalogs the plugins ship:
  `scripts/generate_task_catalog.py` parses the task packages of the workspace plugins
  (`plugins/qdash-qubex/src/qdash_qubex/tasks/`, `plugins/qdash-qubex-emulator/src/qdash_qubex_emulator/tasks/`) with `ast`, without importing them,
  through `src/qdash/api/lib/task_catalog/`. Keep task names, `TaskDocumentation`, and
  parameter specs as literal declarations or recognized helper calls. Moving them behind an
  unrecognized factory silently drops them from the catalog.
- Look up tasks only with `backend_tasks(backend)` from `qdash.workflow.calibtasks`; defining or
  importing a `BaseTask` subclass registers it nowhere. `common/plugins/task_sources.py` orders
  the plugin task sources for the worker and the API; change precedence there, not in a caller.
- Custom tasks outside the package load from `CALIB_TASKS_EXTRA_PATHS` through
  `calibtasks/extensions.py`; keep its override and naming rules in step with
  `src/qdash/api/lib/task_catalog/overlay.py`.
- Run `mise exec -- ./scripts/generate.sh generate-task-catalog` after editing declarations and review the plugins'
  `task_catalog.json` files, such as `plugins/qdash-qubex/src/qdash_qubex/task_catalog.json`;
  a drift test fails until you do.
- Declare Qubex inputs and outputs with `inputs(...)` and `outputs(...)` from
  `qdash.plugin_sdk` and the `ParameterDef` registry in
  `plugins/qdash-qubex/src/qdash_qubex/params.py`; do not repeat a parameter's unit, type, or description.
- Store values in the canonical units in
  [Units](../../../docs/src/content/docs/developer-guide/conventions/units.mdx). Convert to and from Qubex
  units only at the backend boundary.
- Keep hardware calls in the run phase and publication policy in `execution/`.

## Backends

- `backends/` holds `BaseBackend` and the registry; QDash core builds in no backend. The `qubex`
  backend and its tasks live in the `qdash-qubex` plugin (`plugins/qdash-qubex/`), and the
  `qubex_emulator` backend in the `qdash-qubex-emulator` plugin (`plugins/qdash-qubex-emulator/`).
  `execution/` and `calibtasks/` depend on `backends/`; it never imports `calibtasks/`, and
  `execution/` and `service/` never import a concrete backend or its tasks
  (`tests/infra/test_architecture_boundaries.py`). Put backend-specific behavior behind a
  `BaseBackend` class hook read through `backend_class(name)`, not a backend-name branch.
- A backend loads through an `adapter` in `config/app/plugins.yaml` or a `qdash.plugins`
  `BackendSpec`; `qubex` and `qubex_emulator` come from their workspace plugins. A backend that borrows
  another backend's tasks sets `inherits_tasks_from` on its manifest, and the loader routes them
  without naming either backend; never name a backend in `calibtasks/loader.py`.

## Tests

- The Qubex emulator simulator in
  `plugins/qdash-qubex-emulator/src/qdash_qubex_emulator/backend/simulator/` is split by domain
  (measurement, calibration, characterization, two-qubit, simulation). Add emulator behavior to the
  module that owns its domain, and keep each module under its line limit.
- Tests run under pytest-xdist `--dist loadgroup`. A test module that uses a `scope="module"`
  fixture sets `pytestmark = pytest.mark.xdist_group("<name>")`.

Run `mise exec -- ./scripts/ci.sh test-workflow` while iterating and follow the root pre-push procedure before pushing.
