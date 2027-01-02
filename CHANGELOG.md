# Changelog

QDash release notes cover changes to calibration workflows, deployments, and daily use.

## 1.13.0 (unreleased)

QDash 1.13.0 unifies the host data and configuration layout (`./data`, `./config.d`, and
`QDASH_PORT`) across Docker Compose and local `qdash server start` installations, installs QDash
as wheels in container images with a separate `deploy/compose.build.yaml` source-build overlay,
publishes versioned standalone deploy bundles, and standardizes calibration-run terminology. Read
every item below before updating; the
[System Updates](https://oqtopus-team.github.io/qdash/user-guide/system-updates/) guide covers the
general update procedures.

### Upgrading from v1.12.x

This release unifies host data under `./data/` and `./config.d/`, splits source builds into
`deploy/compose.build.yaml`, and runs irreversible MongoDB startup migrations. Follow the
step-by-step [Upgrade to v1.13](https://oqtopus-team.github.io/qdash/user-guide/upgrade-v1-13/)
guide before running `./scripts/deploy.sh --tunnel` or `mise run deploy` (it covers stopping the stack, backing up MongoDB, running
`bash scripts/check-upgrade.sh`, migrating directories with `bash scripts/migrate-layout.sh`, and
verifying the migration ledger). `scripts/check-upgrade.sh` is read-only by default; pass
`--fix --dry-run` to preview or `--fix` to automatically rename deprecated `.env` variables and
remove unused ones (with an `.env.bak` backup) while leaving directory moves and manual items
untouched.

### Breaking changes and upgrade requirements

#### Event-driven workflow engine replaces legacy step runner

- **Single workflow engine**: The event-driven workflow engine (`qdash.workflow.core`) is now the
  sole workflow engine; the legacy step-by-step runner and `QDASH_WORKFLOW_ENGINE` selector have
  been removed.
- **Retired legacy schedulers and custom `Step` subclasses**: The legacy `CRScheduler`,
  `steps_runner`, `manual_rounds` runner, and custom Python `Step` subclasses (as well as
  runtime-only `OneQubit`/`TwoQubit` step objects and internal `qdash.workflow.service.targets`,
  `qdash.workflow.service.tasks`, and `qdash.workflow.service.steps` modules) have been removed.
  `CalibrationSession.run()` and `CalibrationSession.validate()` now accept only
  `qdash.calibration` target and step definitions or version 4 spec mappings; import
  `BRINGUP_TASKS` from `qdash.datamodel.calibration_spec`.
- **Composable per-target filtering and explicit `Barrier()` (`spec_version: 4`)**:
  `FilterByStatus` and `FilterByMetric` now evaluate incrementally per target via pure core
  `ConditionGate` nodes (`qdash.workflow.core.conditions`) using current-run `OpOutcome.outputs`
  (even when `update_calibration_parameters=False`, without falling back to `ParamStore`), rather
  than acting as global transform barriers. Add explicit `Barrier(step_id=None)` (`barrier()` in
  TypeScript SDK) wherever global ordering synchronization is required without resetting backend
  sessions or propagating single-target failures. Dynamic two-qubit planners (`qubex-cr`) and
  `GenerateCRSchedule` automatically insert a planning boundary before scheduling pairs from
  surviving candidates. `SPEC_VERSION` is bumped to `4` (older version 1–3 specs are rejected with
  migration guidance); obsolete `service/barriers/filters.py` has been removed, filter outcomes
  and structured exclusion reasons are persisted once per segment in `note["filter_results"]`, and
  the UI (`FlowExecutionPreview`, `CalibrationRunOverview`, `ExecutionDAG`, `ExecutionClient`)
  distinguishes incremental filters, explicit barriers, planning boundaries, and hardware-mode
  barriers.
- **Qubex templates and target planners**: The separate `one_qubit_batch` template has been
  folded into `one_qubit(batch=True)`. Two-qubit CR pair selection and orientation now run
  through the `TargetPlanner` plugin contract (`qubex-cr` in `qdash-qubex`, `identity` in core),
  with hardware exclusion and per-step `max_parallel_ops` caps (default 10) enforced by the
  workflow `Scheduler` (`qdash.workflow.core`) over isolated Dask workers. `ConfigureAll`,
  `parallel_batch`, and `simultaneous_spectroscopy` continue to run as barrier stages.
- **MUX-level bring-up runs on the workflow scheduler**: `BringUp` in the `auto` mode, its default, now
  runs on the workflow scheduler, in one Execution
  with the neighboring steps that have the same scheduling policy. A MUX-level task still runs once
  per MUX, on its representative, and reports the same skipped calls and metrics.
  These behaviors differ:
  - A MUX-level task drives and updates only the qubits the step selected and that are still
    running, as `parallel_batch` does. It used to drive and update every qubit of the MUX.
  - The `serial` policy measures one qubit at a time even when a task sets `multiplex_qubits`, one MUX
    after another. Under the other policies a task that sets
    `multiplex_qubits` measures the qubits of a MUX that are ready for it together, in `OneQubit`
    steps too.
  - `OneQubit` steps with a MUX-level task also run on the scheduler, and both step types refuse
    qubits outside every MUX before the run reserves hardware. Manual rounds that part a qubit
    from the first qubit of its MUX are refused too, when the step has a MUX-level task.
- **`scheduling_policy` replaces the execution modes that set an order**: `BringUp`, `OneQubit`, and
  `TwoQubit` accept `scheduling_policy`, which orders the ready work on the one workflow scheduler and
  never changes the plan of a step. The built-in policies are `wavefront` (the default: each target as
  soon as it can), `serial` (one call at a time), `mux_first` (finish the started MUXes before new ones),
  and `round` (every target finishes a call before any starts the next). Plugins add policies through
  `PluginSpec.scheduling_policies`. `execution_mode` of `BringUp` and `OneQubit` keeps only `auto` (the
  default), `parallel_batch`, `simultaneous_spectroscopy`, and, for `OneQubit`, `manual`. `TwoQubit`
  keeps `automatic` (its default), `auto`, and `manual`; `auto` and `automatic` differ only when the step
  lists `rounds`, which `auto` runs as `manual` and `automatic` rejects. A flow or `spec_version: 4` spec that uses a removed
  mode is refused before it runs; replace it as follows:

  | Removed `execution_mode` | Replacement |
  | --- | --- |
  | `parallel_by_mux` | `scheduling_policy="mux_first"` |
  | `parallel_by_round` | `target_planner="qubex-checkerboard", target_planner_options={"strict_rounds": True}`, or your own `rounds=[...]` |
  | `sequential` | `scheduling_policy="serial"` |

  Both replacements of `parallel_by_round` keep its synchronization: one qubit of each MUX at a time, each
  through its whole task list, and the next round after all of them finish. They differ in the groups, here
  for MUXes 0 and 1:
  - `qubex-checkerboard` keeps the checkerboard groups of earlier releases: `[0, 6]`, `[1, 7]`, `[2, 4]`,
    `[3, 5]`. It plans `OneQubit` steps only.
  - `qubex-local-slot` groups by position in the MUX: `[0, 4]`, `[1, 5]`, `[2, 6]`, `[3, 7]`. Use it for
    `BringUp`.

  `scheduling_policy="round"` alone is another order: every qubit finishes a call before any starts the
  next. Combined with strict rounds, it also makes the qubits of a round wait for each other after each
  call:

  ```python
  OneQubit(
      tasks=[...],
      target_planner="qubex-checkerboard",
      target_planner_options={"strict_rounds": True},
      scheduling_policy="round",
  )
  OneQubit(tasks=[...], rounds=[["0", "8"], ["1", "9"]], scheduling_policy="round")
  ```

  Update saved copies of the templates too: their `execution_mode` parameter is now
  `scheduling_policy`, which defaults to `mux_first`, or to `serial` in the Quantum Machines, Qblox, and
  LabOne Q templates. Schedules and API calls that pass the old parameter need the same change. These
  behaviors also differ:
  - `BringUp`, `OneQubit`, and `TwoQubit` steps that name no policy run in one Execution, where no target
    waits for another, unless a target planner picks the pairs of a `TwoQubit` step from earlier results.
    `qubex-cr`, the default planner of the Qubex backend, does: that step waits for every earlier step
    and starts an Execution of its own. `OneQubit` used to run in rounds of one qubit per MUX by default.
  - A step whose policy differs from the step before it waits for every target of that step and runs in an
    Execution of its own, on the same backend session and workers. It keeps its planned targets, less
    those a filter dropped; the target planners are not asked again.
  - The execution preview shows a step that lists `rounds` without an `execution_mode` as `manual`, as it
    runs, and the execution dialog no longer offers to replace its targets. It reports a step whose
    settings would be refused, such as a removed mode, and blocks the run.
  - The preview and the workflow graph of a run show where a `TwoQubit` step that names no
    `target_planner` waits for the planning of its backend's default planner. They read it from
    `BackendManifest.default_target_planners`, as the worker does. The preview also says when that
    planner may split a `OneQubit` or `BringUp` step into groups that run one after another.
  - A filter on a MUX-level call of a scheduled step now reads each qubit's own result. It keeps
    every qubit whose own values pass and excludes one whose own analysis failed, where it used to
    keep only the MUX's first qubit. After `parallel_batch` it still does.
- **`target_planner` names the target planner of a step**: `BringUp`, `OneQubit`, and `TwoQubit` take the
  target planner that selects their targets in `target_planner` and its settings in
  `target_planner_options`, in flows, both SDKs, and calibration specs. `scheduling_policy` still orders
  the work. No release had these fields, but development builds of 1.13.0 called them `scheduler` and
  `scheduler_options`. A spec that uses a former name is refused with the name to use instead, and a flow
  with an error for the unknown field. Rename them; the names of the planners, such as `qubex-cr`, stay the
  same. Executions of such specs stay readable, without their workflow graph.
- **Plugin diagnostics call target planners by their name**: `schedulers` of a plugin in
  `GET /plugins` and `qdash plugin list --json` is now `target_planners`, and the `duplicate_scheduler` code
  of `qdash plugin doctor` is now `duplicate_target_planner`.
- **Flattened workflow package layout and narrowed public surface**:
  `qdash.workflow.service._internal` has been removed; its modules now live in
  `qdash.workflow.planning` (`pair_planning`), `qdash.workflow.execution` (`dask_cluster`,
  `barriers/`, `settings`, `call_types`, `failure_reports`, `memory_logging`,
  `task_finalization`), and `qdash.workflow.service` (`spec_conversion`, `spec_runner`, `runtime`,
  `runs`, `flows/`). `qdash.workflow.execution` has no imports from `qdash.workflow.service`, and
  barrier workers receive their session opener explicitly through `StepRuntime.worker_session_opener`
  rather than import-time registration. `CalibrationSpec` is now the single source of truth from
  entry to execution (`StepSequence`, runtime `TwoQubit`, `AllMuxTargets`, `AllQubitTargets`, and
  eager `build_steps()` have been removed; barrier steps are built on demand), and
  `qdash.workflow.service.__init__` re-exports only the execution API (import declarative targets
  and steps from `qdash.calibration`).
- **Workflow package structure (`core/`, `planning/`, `execution/`)**: The workflow internals are
  now split into a pure scheduling core (`qdash.workflow.core` with `Scheduler`,
  `ResourceTracker`, `ParamStore`, `DependencyTracker`, and zero runtime/Prefect/Dask/DB
  imports), a spec-lowering and target-planning layer (`qdash.workflow.planning`), and the
  runtime execution layer (`qdash.workflow.execution`, replacing `qdash.workflow.engine` with
  `session.py` and `batch_runner.py`). `qdash.workflow.__init__` lazily imports service symbols so
  `import qdash.workflow.core` loads no runtime dependencies.
- **Retired scheduler plugin interfaces and `qdash-plugin-sdk` 1.5.0**: The legacy
  `OneQubitSchedulerPlugin`, `TwoQubitSchedulerPlugin`, `SchedulePlan`,
  `ResourceConflictOneQubitScheduler`, `ResourceConflictTwoQubitScheduler`, `SchedulerSpec`,
  `SchedulerKind`, and `BaseBackend.default_*_scheduler_plugin()` contracts have been removed.
  Plugins now register target planners via `TargetPlannerSpec(name, target)` in
  `PluginSpec.target_planners` (`qdash.plugin_sdk`; `TargetPlanner` protocol moved to
  `qdash.plugin_sdk.target_planner`). `qdash-plugin-sdk`
  1.5.0 also adds `BatchCapability` on backends and `BatchSpec` / `BatchMode` on `BatchRunner`
  (`BatchSpec.grouping` says whether a runner gains from batching any targets, those of a MUX, or none),
  allowing each backend to declare its 1Q/2Q batch limits and auto-batch modes while enforcing
  bounds at planning, session, and execution time (including clamping explicit profiles when a
  backend declares no `BatchCapability`).
- **Calibration writes no longer block later tasks of a run**: Overwriting a parameter no longer
  invalidates the results computed from its old value. An expired or explicitly invalidated input
  still keeps a task from running. Explicit invalidation covers a write that did not succeed or was
  never acknowledged and a stored value that cannot be read, and it extends to every result computed
  from that value. When an input changes before the measurement starts, the task is admitted again.
- **A result measured with an invalidated input fails and is taken back**: When an input is invalidated
  while a task measures with it, the task ends as failed, so no filter passes its target. QDash then
  takes back each value the task published, unless a newer one replaced it:
  - A parameter gets the value it had before, exactly as it was stored, and later tasks use that one.
    Its previous provenance version is current again, and the backend parameter files get back what
    they held.
  - A value from before that can no longer be used either, because it expired or was invalidated too,
    does not come back: the parameter is removed from the database and from the backend parameter
    files, and has no current provenance version. Its entries of the master calibration note are
    removed too, such as the Qubex pulse or cross-resonance entry it belongs to; the notes of single
    tasks stay. Calibrate it again.
  - A parameter the database had no value for is removed from it again, and the backend parameter files
    get back what they held, such as a value set by hand.

  The same applies to the values a batch had already stored when it was cancelled, lost its device,
  or could not save the rest of its results, so a later run does not start from them. Cancelling a
  run also stops it from starting further batches.

  The files are changed only when the backend's exporter can undo a write, and the task's error names
  one that could not be. A value someone else wrote there meanwhile stays, except
  over a qubit of the same batch that had measured the value it already had: its stored value may be
  written again. A setting that another
  qubit of the same batch also published, such as the capture delay of their MUX, keeps that qubit's
  value.
- **Calibration notes are published once a result is accepted**: In a batched run, the entries a task
  adds to the calibration note, such as the Qubex master note, now reach it after its batch ends and
  before the next one starts. Those of a result measured with an invalidated input never do, whether
  the result was accepted or rejected, nor do those of a batch that left the state of the device
  unknown. Other rejected results and runs that do not update parameters
  still publish theirs. An error while publishing is
  logged and no longer fails the task. Backends opt in with
  `qdash.plugin_sdk.DeferredCalibrationNoteCapability` (`extract_note`, `publish_note`, and the
  optional `clear_note`), added to `qdash-plugin-sdk` 1.5.0; for one that only has `CalibrationNoteCapability.update_note`, the note is
  still updated while the task runs. A Qubex session now starts from the master note of its execution
  each time it connects, not from the note file the last session saved. This also overwrites a file
  named by `note_path`. It publishes only the entries that changed since then, so a reused worker no
  longer puts an old entry back over a newer one of another worker.
- **Every segment must finish before the next one starts**: `run_segments()` now makes the same check
  as `run_spec()` and stops with an error, instead of starting the next calibration or barrier
  segment, when a segment leaves operations unfinished or a filter undecided.
- **A failed input holds back its readers in later segments too**: By default, a task that reads what
  a failed task of an earlier segment should have written is skipped, as within one segment, also
  after a `GenerateCRSchedule`. It runs when the failed task has `on_failure="continue"`, when a
  later task wrote the parameter successfully, or after a step that sets up or calibrates the
  hardware itself, such as `ConfigureAll`.
- **Parallel batch visibility in Prefect and QDash UI**: Inside a Prefect flow run, each executed
  batch runs under one driver-side Prefect `@task` (`prefect_observer.BatchObserver`) so parallel
  batch execution appears directly in the Prefect timeline without double-scheduling. Compact
  runtime telemetry (`peak_active`, `task_runs`, `worker_ids`, `worker_pids`) is stored in
  `ExecutionRecord.note["runtime"]` and surfaced in the QDash execution run summary.

#### One public port and one override directory

`QDASH_PORT` is the port browsers open in both Docker Compose (Caddy's published port) and
`qdash server start`, `5714` when unset in both, so one `.env` serves both. `UI_PORT` and, for
`qdash server start`, `API_PORT` still work when `QDASH_PORT` is unset. The API container and
`qdash server start --external` still bind `API_PORT`, `5715` when unset. Compose mounts
`QDASH_CONFIG_OVERRIDE_DIR`, by default `./config.d`, at `/app/config.d`; the legacy
`QDASH_CONFIG_OVERRIDE_PATH` still works. A deployment that relied on the previous defaults,
`./config.local` (`compose.yaml`) or `./config` (`deploy/compose.yaml`), must move its override
files to `./config.d` or set `QDASH_CONFIG_OVERRIDE_DIR` to the old directory.
`qdash server config validate` warns (`deprecated-env-var`) about `UI_PORT` and
`QDASH_CONFIG_OVERRIDE_PATH`.

#### Docker host data moves under `./data`

`compose.yaml` and `deploy/compose.yaml` now default to the same host layout as a
`qdash server start` home: `CALIB_DATA_PATH` to `./data/calib` (was `./calib_data`),
`MONGO_DATA_PATH` to `./data/mongo/db` (was `./mongo_data/data/db`), `POSTGRES_DATA_PATH` to
`./data/postgres` (was `./postgres_data`), and `QUBEX_CONFIG_PATH` to `./data/plugins/qubex` (was
`./config/qubex-config` in a checkout and `./qubex-config` in `deploy/`). A variable set in `.env`
or the shell keeps its directory, even the earlier default. `./scripts/deploy.sh`,
`mise run deploy`, `mise run deploy-local`, and `python3 scripts/check_deploy_config.py --prebuilt` stop before starting
anything while an earlier directory, or
`./config.local`, holds files, its variable is unset, and the new directory is absent or empty.
With the stack stopped, `bash scripts/migrate-layout.sh --dry-run`
shows the moves and `bash scripts/migrate-layout.sh --execute` moves the directories and rewrites the old
default paths in `.env`, backing it up when rewritten (as `.env.bak` or a timestamped copy); it
never overwrites a non-empty directory, and it changes nothing while the stack runs (or Docker
cannot tell), a legacy path is a symlink or exported by the shell, or `.env` uses syntax it cannot
rewrite safely (a UTF-8 byte order mark, `NAME: value`, or multiline quoted values). The deploy
validator (`scripts/check_deploy_config.py`) accepts a UTF-8 byte order mark and `NAME: value`
assignments, and stops when a layout variable uses a quoted value spanning lines. Early `develop`
or `beta` deployments that already placed MongoDB files directly in `./data/mongo/` with
`MONGO_DATA_PATH` unset must stop the stack and move those files into `./data/mongo/db/`, or set
`MONGO_DATA_PATH=./data/mongo` in `.env`; `scripts/check-upgrade.sh`,
`scripts/check_deploy_config.py`, and `scripts/migrate-layout.sh` catch files sitting directly in
`data/mongo/` (outside `db/`) while `MONGO_DATA_PATH` is unset and `data/mongo/db` is absent or
empty. A prebuilt installation that kept overrides in `./config` moves them
to `./config.d` by hand. The script needs only bash, so a prebuilt installation downloads it next
to `compose.yaml`. The checkout no longer tracks `calib_data/.gitkeep` and
`mongo_data/**/.gitkeep`.

To relocate `data/` and `config.d/` together to another host directory, set `QDASH_HOME` in `.env`
(or the shell) to an absolute path such as `QDASH_HOME=/srv/qdash`: all five bind mounts default to
`${QDASH_HOME:-.}/data/...` and `${QDASH_HOME:-.}/config.d`, while any individual path variable
still wins over `QDASH_HOME`. Every `.env`-reading container blanks `QDASH_HOME` inside the
container. Do not point a Compose stack at the `QDASH_HOME` of a `qdash server start` instance:
even though both store MongoDB files under `data/mongo/db/`, a native instance manages its own
`mongod` (`data/mongo/qdash-mongod.json`), generated credentials (`config/mongo-credentials.json`),
and SQLite Prefect database there, and both `scripts/check-upgrade.sh` and
`scripts/check_deploy_config.py` refuse a native home (whether via `QDASH_HOME` or the project
directory itself). The
shell wins over `.env`, so when the shell exports `QDASH_HOME` for a local instance, setting it in
`.env` has no effect on Compose. Before running Compose, unset it in the shell and set the
deployment's home in `.env` if it needs one, or export the deployment's own home instead.

#### `QUBEX_CONFIG_PATH` and `config.d/plugins/qubex.yaml`

`QUBEX_CONFIG_PATH` names the Qubex configuration tree in `.env`, for Docker Compose, and for
`qdash server start`, whose default is `data/plugins/qubex` in the instance home, the directory
the Qubex plugins resolve. The legacy `CONFIG_PATH` still works, and `qdash server config validate`
warns about it (`deprecated-env-var`). The two fall back differently. `qdash server start` and
the services use `CONFIG_PATH` when `QUBEX_CONFIG_PATH` names no existing directory. Docker
Compose mounts `CONFIG_PATH` only when `QUBEX_CONFIG_PATH` is unset or empty: a non-empty
`QUBEX_CONFIG_PATH` is mounted even if its directory does not exist yet. Compose now sets
`QUBEX_CONFIG_PATH=/app/config/qubex-config` and an empty `CONFIG_PATH` in the `api` and
`user-flow-worker` containers, so the host path in `.env` never reaches them.

The Qubex workflow settings `seed_import`, `params_updater`, and `github` move to the `qubex`
plugin's `config`, usually `config.d/plugins/qubex.yaml`, which takes precedence over
`config.d/app/workflow.yaml` and the bundled `config/app/workflow.yaml`. A
`config.d/app/workflow.yaml` still works; `qdash server config validate` warns about it
(`deprecated-config-file`). It rejects unknown or mistyped settings in `plugins/qubex.yaml`,
including a null section or `branch` and a file name that is not a plain `.yaml` name, so a
setting the workflow would refuse fails validation instead of a calibration run. The settings of
a `qubex` entry with `enabled: false` are not applied. Move
its settings under `config:` in `config.d/plugins/qubex.yaml`.

#### Images install QDash as wheels

The root `Dockerfile` replaces `src/qdash/api/Dockerfile` and `src/qdash/workflow/Dockerfile`,
and the `qdash-api` and `qdash-workflow` dependency projects are removed: the root `qdash-app`
project is the server's only project, and `uv sync --package qdash-workflow` no longer works. Use
`uv sync --package qdash-app` for the server alone.

- In a checkout, `docker compose` alone no longer builds from source: `compose.yaml` runs the
  published images, with the Agent only under `--profile agent`, and `deploy/compose.build.yaml`
  adds the source build. Use `./scripts/deploy.sh` (or `mise run deploy-local`;
  pass `--tunnel` or run `mise run deploy` to include the `tunnel` profile),
  `./scripts/compose.sh up -d --build` (a wrapper around `scripts/source_compose.py`), or pass both
  files: `docker compose -f compose.yaml -f deploy/compose.build.yaml up -d --build`, with
  `-f compose.override.yaml` last when you have one. If you set `COMPOSE_FILE`, add
  `deploy/compose.build.yaml` to it. `mise` tasks cover the same workflow: `mise run compose`,
  `mise run build`, `mise run deploy`, and `mise run deploy-local` (run `bash scripts/check-upgrade.sh`
  and `bash scripts/migrate-layout.sh` for upgrade checks and layout moves).
- Images built with `./scripts/compose.sh`, `./scripts/deploy.sh`, and `mise run` commands
  carry their commit in the `org.opencontainers.image.revision` label, as the published images do.
  `mise run build` only builds the images. After a new commit, the next deployment, such as
  `./scripts/deploy.sh`, `mise run deploy-local`, or `mise run deploy`, recreates the QDash
  containers even when the build is cached.
- `deploy/compose.build.yaml` builds `api` and `user-flow-worker` from the root `Dockerfile` and
  mounts no importable `src/qdash`, SDK, or plugin source, so a source change needs a rebuild with
  `./scripts/deploy.sh` or `mise run deploy-local` (`mise run compose -- up -d --build --force-recreate api`
  for the API; `mise run compose -- up -d --build --force-recreate user-flow-worker` for the worker). Use `mise run dev` for hot reload. The API runs
  `qdash server start --external --no-ui --server gunicorn`, which applies the migrations and then
  runs gunicorn, and the worker `qdash worker start`; update a `compose.override.yaml` that sets
  `command: python start_worker.py` or `gunicorn main:app`. `API_WORKERS` and `API_PORT` keep
  their meaning.
- A `compose.override.yaml` that builds from either removed Dockerfile builds from
  `./Dockerfile` with `target: api` or `target: worker`; `WORKFLOW_UV_EXTRAS=""` is no longer
  needed for `worker-base`.
- The worker no longer mounts `CALIB_TASKS_PATH` over its task package. The worker runs custom
  tasks only through `CALIB_TASKS_EXTRA_PATHS`; `CALIB_TASKS_PATH` replaces tasks in the API's
  catalog only.
- A plugin image built `FROM` `qdash-worker-base` gets `qdash-plugin-sdk` at the QDash release
  or beta version, such as `1.13.1b42`, instead of `0.0.0`, and no `PYTHONPATH`.

#### `qubex` and `emulator` extras of `qdash-app`

The `qubex` extra of `qdash-app` now installs only `qdash-qubex`; `qdash-qubex-emulator` moved to
the new `emulator` extra. An installation that used `qdash-app[qubex]` for the `qubex_emulator`
backend installs `qdash-app[qubex,emulator]`. In the root `Dockerfile`, `API_UV_EXTRAS` and
`WORKFLOW_UV_EXTRAS` default to `--extra qubex --extra slack`; `--extra emulator` is added
automatically only when `QDASH_DEFAULT_BACKEND=qubex_emulator` (passed from `DEFAULT_BACKEND` by
`deploy/compose.build.yaml`) or when added explicitly to `API_UV_EXTRAS` or `WORKFLOW_UV_EXTRAS`.

#### Legacy workflow entry points removed

`qdash.workflow.service.CalibService` and the built-in task list constants `CHECK_1Q_TASKS`,
`FULL_1Q_TASKS`, `FULL_1Q_TASKS_AFTER_CHECK`, and `FULL_2Q_TASKS` are removed. Saved flows that
still import them fail to load; migrate those flows to `CalibrationSession` and explicit
`TaskCall` lists before or after upgrading.

#### Plugin SDK task lifecycle and capability updates

- Custom tasks written against an earlier `qdash-plugin-sdk` preview follow the new task
  lifecycle; a task class that still defines `preprocess`, `batch_run`, or
  `extract_batch_raw_data` raises `TypeError` when it is defined:
  - Rename `preprocess(backend, qid)` to `resolve_inputs(backend, qid)`, leave the resolved
    inputs in `self.input_parameters`, and return `None`. `PreProcessResult` is removed. The
    default `resolve_inputs` already resolves `input_spec` from stored calibration.
  - Change `postprocess(backend, execution_id, run_result, qid)` to
    `postprocess(backend, qid, run_result)` and `extract_raw_data(run_result)` to
    `extract_raw_data(backend, qid, run_result)`. Return `self.output_parameters` instead of
    `attach_execution_id(...)`; QDash stamps the execution and task ids. `attach_execution_id`
    and `attach_task_id` are removed.
  - Move a `batch_run` into a `BatchRunner` returned from the task's `batch_runner` property; a
    task without one no longer runs in a batch. `batch_run_stub` and `extract_batch_raw_data`
    are removed: rename `BatchRunner.prepare_inputs` to `resolve_inputs`, and reorder
    `BatchRunner.extract_raw_data` to `(backend, qids, run_result)` and
    `BatchRunner.postprocess` to `(backend, qid, run_result)`. When the runner's
    `extract_raw_data` returns `None`, QDash calls the task's `extract_raw_data` for each qid.
  - `assert_task_conforms` in `qdash.plugin_sdk.testing` no longer takes `execution_id`.
  - The `params` mapping a task is built with no longer accepts the old keys `input_parameters`
    and `calibration_inputs`; passing either raises `ValueError`. Rename `input_parameters` to
    `run_parameters` (shared run values) and `calibration_inputs` to `input` (calibration input
    overrides). The task instance's `input_parameters` attribute is unchanged.
  - `RunResult.r2` and `RunResult.has_r2` are removed, and `RunResult` refuses any field but
    `raw_result`. Report a fit's R² from `postprocess` as
    `PostProcessResult(quality_metrics={"r2": value})`, or with `r2_quality_metrics(r2)`, which
    leaves out a missing or non-finite R². QDash checks only that reported R² against
    `r2_threshold`; a result that reports none is not judged on R². `BaseTask.check_fit_quality`
    returns the reason a fit cannot be trusted. The built-in Qubex tasks that fit a curve now
    fail with "R² value is missing" when the fit returns no R², instead of completing without
    updating parameters.
- Backends written against an earlier `qdash-plugin-sdk` preview replace
  `ConfigPersistenceCapability`, which is removed, with two capabilities: implement
  `create_params_updater` on a `ParameterExportCapability`, and implement `config_root`,
  `files_for_sync(...)`, and `supports_sync` on a `ConfigSyncCapability`. A backend that only
  writes parameter files the configuration repository does not track offers a
  `ParameterExportCapability` alone, without `supports_sync=False`. A backend that leases shared
  lab resources can report the lease as a `SharedResourceCapability`.
- `BaseBackend` drops abstract `get_instance()` and `is_connected` from the shared contract, so a
  minimal backend implements only `name` and `connect()`. Concrete backends may keep their own
  typed session accessors and `is_connected` properties internally; QDash never calls them. In
  `qdash.plugin_sdk.testing`, `assert_backend_conforms` and `assert_backend_thread_safe` no longer
  call `get_instance()` or check `is_connected`, and `assert_backend_conforms` checks idempotent
  `disconnect()` and calls `CalibrationNoteCapability.update_note(..., task=None)`.
- `ConfigSyncCapability` removes `ConfigRepositoryLayout`, `layout`, and `synced_layout()`.
  Backends that sync configuration with GitHub override `config_root` and
  `files_for_sync(*, chip_id, file_type, project_id=None, username=None, file_names=None) -> tuple[Path, ...]`,
  and callers use `synced_config_root()` instead of `synced_layout()`. Core (`GitHubIntegration`)
  handles Git transport, rejects paths or symlinks escaping `config_root` or targeting `.git`, and
  enforces `params_file_names` allowlists against the resolved repository filename. Alongside this,
  `CalibrationNoteStore.latest_master_note()` now takes `project_id: str | None` and an optional
  `username: str | None = None` keyword argument (raising `ValueError` when both are `None`);
  update custom `CalibrationNoteStore` implementations to accept `username=None`.
- `CalibrationNoteCapability.save_note` and `BaseTask.persist_calibration_note` are removed from
  the shared SDK contract (`persist_calibration_note` moves to `QubexTask` in `qdash-qubex`).
  Initialize per-execution notes in `BaseBackend.prepare_for_execution`, and update
  `CalibrationNoteCapability.update_note(...)` implementations to accept the optional
  `task: TaskDescriptorProtocol | None = None` parameter so each capability owns task-level note
  opt-out.
- `ParamsUpdater` is narrowed to a `@runtime_checkable` protocol requiring only
  `update(qid, output_parameters) -> set[str]`, and `snapshot` and `restore` are removed from the
  shared SDK protocols (concrete exporters may keep them internally). A new `@runtime_checkable`
  `VerifiedParamsUpdater(ParamsUpdater, Protocol)` adds `target_files`, `apply`, `rollback`, and
  `verify` for agent-managed apply; agent candidate apply refuses backends whose updater implements
  only `ParamsUpdater`. When a GitHub push narrows to configured `params_file_names`, publication
  includes `target_files()` for a `VerifiedParamsUpdater`, whereas for a minimal `ParamsUpdater`
  it knows only the files returned by `update()`.
- `BaseTask.registry` is removed from `qdash-plugin-sdk`: defining or importing a task class no
  longer registers it, so an import cannot change which task a run uses. `PluginSpec`,
  `BackendSpec.task_modules`, `TaskSpec`, `CALIB_TASKS_EXTRA_PATHS`, and their precedence are
  unchanged, and most plugins need no change. Check these cases:
  - Replace `BaseTask.registry[...]` in a plugin's scripts or tests with the task classes
    themselves, such as the package's `ALL_TASKS`.
  - When a task package defines `ALL_TASKS` as a list or tuple of task classes, the worker loads
    exactly those and logs a warning for a task it leaves out. Any other task module contributes
    the task classes its attributes hold, directly or in a list, tuple, or dict, and a package
    without `ALL_TASKS` also those of all its submodules. The worker now imports every submodule of
    such a package, including ones the package does not import; it logs and leaves out one that
    fails. Define `ALL_TASKS` when the package holds drafts, scripts, or tests. Bind a generated
    class, or a class from a module outside the declared package, to a name there.
  - Two unrelated classes with the same task name in one module, or in one `ALL_TASKS`, now raise
    `ValueError` instead of the later one winning; in a `CALIB_TASKS_EXTRA_PATHS` directory the
    module is logged and left out. A subclass still replaces the task it extends.
  - A custom module under one backend's directory that defines a task for another backend adds
    the task to that backend but no longer replaces a task that backend already defines. The
    result no longer depends on the order in which backends load.
  - A `TaskSpec` with a `catalog` that repeats a module of an earlier source next to a new one
    now loads all its modules at its own position, as the API lists them. Without a `catalog`, a
    repeated module still loads only at its first position.
  - A task class whose `name` is not a string, `None` included, raises `ValueError` when it is
    defined. A base class that is not a task itself keeps the default `name = ""`.
  - An `on_tasks_loaded(backend)` hook can no longer read or change the loaded tasks. A task class
    it adds to its module still joins the backend's tasks.
  - `assert_task_conforms` no longer checks registration, and `isolated_task_registry` only
    forgets imported modules.
- `qdash.plugin_sdk.quality_warnings` is removed from `qdash-plugin-sdk`. Its
  `frequency_edge_warning` is a Qubex CW spectroscopy heuristic and now lives in the
  `qdash-qubex` plugin; a plugin that imported it defines its own edge check.
- Plugin SDK contract 1.5.0 makes batching backend-specific and retires the V1 scheduler
  plugin contract:
  - The V1 scheduler plugin types are removed: `OneQubitScheduleInput`,
    `TwoQubitScheduleInput`, `SchedulePlan`, `OneQubitSchedulerPlugin`,
    `TwoQubitSchedulerPlugin`, `ResourceConflictOneQubitScheduler`,
    `ResourceConflictTwoQubitScheduler`, and `BaseBackend.default_one_qubit_scheduler_plugin()`
    and `default_two_qubit_scheduler_plugin()`. `SchedulerSpec` and `SchedulerKind` are replaced by
    `TargetPlannerSpec(name, target)` in `PluginSpec.target_planners` (`qdash.plugin_sdk`).
    Port a scheduler plugin to `TargetPlanner`, register it with a `TargetPlannerSpec` whose `name` is
    the planner's own, and name it
    in the new `BackendManifest.default_target_planners`, a mapping from the kind of step to the
    planner of steps that name none, such as `{"two_qubit": "my-lab-cr"}`. The worker and the
    API both read it, and a kind left out, or a backend without a manifest, uses `identity`. It replaces
    `BaseBackend.default_target_planner(kind)` and `BackendManifest.default_two_qubit_planner` of
    development builds, which are removed. QDash itself keeps two-qubit pairs that share a
    qubit, a MUX, or a wiring resource in separate rounds.
  - A `BatchRunner` declares what one batch may hold with the new `batch_spec` property, a
    `BatchSpec(max_targets, mode, target_kind, disjoint_resources)`. The default,
    `BatchSpec()`, holds one target, so a runner that declares none is never batched with
    other targets; declare `max_targets` above 1 to batch. A backend declares its own bounds
    with `BatchCapability(max_one_qubit_batch, max_two_qubit_batch, auto_batch_modes)`; a
    backend without one runs one target per call. The workflow engine no longer infers batch
    sizes from the chip's MUX layout.
  - A step's `batch` field keeps its values: `false` never batches, and `true` requires every
    call to have batch execution and no input overrides. When `batch` is unset, a call is
    batched only when the backend lists its runner's `mode` in `auto_batch_modes`, both bounds
    exceed one, and it overrides no input. `qdash-qubex` and `qdash-qubex-emulator` list no
    mode, so Qubex steps batch only with `batch: true`, at most 16 qubits or 8 couplings per
    call and one qubit per MUX; its Configure, CW spectroscopy, and other runners that declare
    no `batch_spec` now run one qubit per call.
  - `qdash-qubex`, `qdash-qubex-emulator`, and `qdash-qm` require contract 1.5.0. The
    experimental `qdash-qm` backend describes each qubit's controller ports from the QuAM
    wiring through `load_wiring_ir`,
    measures T1, Hahn echo, and power Rabi on several qubits in one simultaneous QUA program
    (bounded by the new `max_batch_qubits` backend option, else every QuAM qubit), and batches
    them unasked.

#### Calibration run terminology

Calibration pipeline endpoints, response fields, SDK namespaces, and agent tools now use
calibration-run and calibration-spec names; upgrade the API, workers, SDKs, and `pi-qdash`
together:

- **API routes and Prefect deployment**: `/calibration-pipelines/*` moves to `/calibration-runs/*`
  (`GET /catalog`, `POST /validate`, `POST /execute`, `POST /plans`, `GET /plans/{plan_id}`, and
  `POST /plans/{plan_id}/execute`), and the worker system deployment moves from
  `calibration-pipeline/system-calibration-pipeline` to `calibration-run/system-calibration-run`.
- **API response fields**: `pipeline` becomes `run_progress`; `pipeline_runs`,
  `pipeline_run_total`, and `pipeline_runs_omitted` become `runs`, `run_total`, and
  `runs_omitted`; `pipeline_run_id` becomes `calibration_run_id`; `pipeline_dispatch_status`
  becomes `run_dispatch_status`; `pipeline_name` is removed in favor of `run_name`; and
  `CalibrationRunKind` uses `"spec"` instead of `"pipeline"`.
  `ValidatePipelineResponse` is renamed to `ValidateCalibrationSpecResponse`.
- **SDKs and `qdash-client`**: Python replaces `QDash.pipelines` with `QDash.calibration_runs`,
  `qdash.sdk.pipeline.Pipeline` with `qdash.sdk.calibration_spec.CalibrationSpec`, and
  `qdash.calibration.pipeline_spec` with `calibration_spec`. TypeScript replaces `qdash.pipelines`
  with `qdash.calibrationRuns` and `PipelineRun` with `CalibrationSpecRun`.
  `QDashClient.wait_for_execution` renames `whole_pipeline` to `whole_run`.
- **`pi-qdash` and MCP tools**: `qdash_get_pipeline_catalog` becomes
  `qdash_get_calibration_catalog`, `qdash_plan_pipeline` becomes
  `qdash_validate_calibration_spec`, `qdash_create_pipeline_plan` becomes
  `qdash_create_calibration_plan`, and `qdash_run_pipeline` becomes `qdash_run_calibration`.
- **MongoDB collections**: The `rename-calibration-run-collections-v1` startup migration
  automatically renames `calibration_pipeline_runs` to `calibration_runs`,
  `calibration_pipeline_plans` to `calibration_plans`, and `pipeline_launches` to `run_launches`
  (unless `--skip-migrations` is passed). Stop old API and worker processes before upgrading and
  back up MongoDB beforehand; older releases do not read the renamed collections after rollback.

#### Standalone notes removed in favor of Forum

Chip notes, pinned target summaries, metric notes, and task-result notes are removed; use Forum
topics linked to a chip, qubit, coupling, or task result instead. Cryostat and cool-down notes stay.

- **API**: The `/chips/{chip_id}/note`, `/chips/{chip_id}/notes-summary`,
  `/chips/{chip_id}/note-events`, `/note-events/*`, `/task-results/{task_id}/note`, and qubit and
  coupling `note` and `metric-notes` endpoints are gone. Chip, qubit, and coupling responses no
  longer carry `note` or `metric_notes`, and `PATCH /chips/{chip_id}` rejects `note` and other unknown fields
  with HTTP 422.
- **SDKs, `qdash-client`, and `pi-qdash`**: The note operations are removed, including
  `QDashClient.get_task_note`, `upsert_task_note`, and `delete_task_note`, and the `task_note`
  query kind of `pi-qdash`.
- **Migration CLI**: `metric-notes-to-target-notes`,
  `metric-notes-to-latest-cooldown-target-notes`, and `legacy-target-notes-to-comments` are
  removed.
- **Existing data**: Nothing is copied to Forum. The `chip_note`, `target_note`, `metric_note`, and
  `note_event` collections and the note fields on stored records stay in MongoDB, unread. Copy
  anything you still need before upgrading.

#### Agent chat collections renamed and per-chip execution counters retired

- The `rename-agent-chat-collections-v1` startup migration renames `copilot_chat_session` to
  `agent_chat_session`, `copilot_chat_turn` to `agent_chat_turn`, `copilot_store_teardown` to
  `agent_chat_store_teardown`, and `copilot_store_generation` to `agent_chat_store_generation`
  (unless `--skip-migrations` is passed). Stop old API and worker processes before upgrading and
  back up MongoDB beforehand; older releases do not read the renamed collections after rollback.
- Allocating execution IDs and listing the dates of a chip no longer read the `execution_counter`
  collection, which `project_execution_counter` replaced in 1.10.0; both use the project-wide
  counter and the stored history. Migrations for data of earlier releases still process
  `execution_counter` where it exists. QDash neither creates nor drops it.

#### Rolling back

Database migrations of 1.13.0 (including `rename-calibration-run-collections-v1`,
`rename-agent-chat-collections-v1`, and `rename-quel3-capture-delay-ns-v1`) are not reversed by checking out an earlier tag. To return to
v1.12.x, restore the MongoDB backup taken before the update; if you ran
`scripts/migrate-layout.sh`, move migrated directories back to their earlier paths and, when the
script rewrote `.env`, restore the backup file it printed (`.env.bak` or a timestamped copy).

### Deployment and runtime highlights

- The execution page stays responsive for runs of thousands of tasks. Its flow graph draws one node
  per planned call with status counts, keeps its layout, zoom, and selection while the run
  progresses, and can center on the running calls. Select a node to page through its task results,
  or its failed count to list only the failures. Individual tasks remain available for runs of up to
  300 tasks.
- `GET /executions/{execution_id}` accepts `include_tasks=false` to omit the task results, and
  `GET /executions/{execution_id}/graph` accepts `include_qids=false` to return empty `qids` lists
  while still reporting `skipped`, `qid_count`, and `sample_qids`. Both default to `true`.
  `GET /task-results` accepts an exact `graph_node_id` filter to match a graph node without mixing
  legacy tasks and planned calls. The API adds an index on the task results of a planned call at
  startup.
- `GET /executions/{execution_id}` also accepts `include_run_progress=false`, and
  `GET /calibration-sessions/{calibration_session_id}/runs/{run_id}` accepts
  `include_figures=false`, to leave out what a caller does not show. Both default to `true`.
  `GET /calibration-sessions/{calibration_session_id}` no longer lists `figure_paths` for the steps
  of its runs; read the run itself for them.
- A calibration session page shows the planned workflow of each run: its segments, steps, and
  barriers, including those not started, with per-step task counts, target-plan counts, and filter
  candidate count changes. It covers runs launched with a calibration spec and Python workflows,
  whose `session.run()` calls now record the spec they ran and are shown apart. An execution page
  shows where the execution stands in its run and links to the other segments. Its flow graph can
  switch between the recorded tasks (**Actual task dependencies**) and the run's plan
  (**Planned workflow**), and can collapse the calls of a step into one node. Runs that recorded no
  spec, including Python workflows run before this release, keep the list of recorded steps.
- `GET /calibration-sessions/{calibration_session_id}/runs/{run_id}` returns this plan as
  `workflow_overview`; it is `null` for a run that recorded no spec.
- Each step in `run_progress` and `workflow_overview` takes its status from its own tasks and adds
  `task_completed`, `task_running`, `task_skipped`, and `task_cancelled`. A task retried on a target
  counts once. A step with a failed or never finished task is now `failed` even when its execution
  completed, a step that ran no task is `skipped`, and `task_finished` includes cancelled and
  skipped tasks. The status of the whole run is unchanged.
- An execution page counts active tasks apart from workers. It says that batch and worker telemetry
  is unavailable while the execution runs, and shows the recorded batches, peaks, workers, and
  quarantined resources in **Segment Summary** once the segment has ended.
- An execution page shows the recorded **Target Plan** of each step: the planner and its settings,
  the selected targets, and the excluded ones grouped by reason. **Task Topology** marks the plan on
  the chip, so excluded targets, failures, and selected targets without a result can be told apart.
  Executions without a recorded plan show neither.
- System admins can control which events each enabled plugin's hooks receive, such as Slack
  notifications, from **Admin** > **Plugins**: stop or mute delivery, or choose event types one by
  one or by category. Changes reach the API and the workflow workers within seconds, without a
  restart. Overrides live in the new `plugin_hook_settings` collection, which holds no secrets.
- Task results now persist durable native parameter export state in `native_export`
  (`NativeExportRecord` / `NativeExportStatus`), separating authoritative calibration database
  publication (`database_updated`) from backend-native file synchronization without claiming an
  atomic cross-store transaction. Persisted export diagnostics and file identifiers redact
  `Authorization`, `Cookie`, and `Set-Cookie` headers, escaped quoted values, credentials, and
  full URL queries and fragments (`?***` / `#***`), bounded to 500 characters. Existing
  historical task results require no migration and read `native_export` as `None`.
- `ResultSaver` expands its native export fault boundary: it checkpoints `pending` before export
  (refusing unrecorded native writes if checkpoint storage fails), checks for superseded
  parameters before writing, re-reads the database after writing to catch up concurrent updates,
  and preserves committed calibration database values on checkpoint, exporter creation, mapping,
  write, or verification failures—recording the `native_export` outcome and emitting a
  `backend_params_export_failed` warning instead of failing the task.
- `NativeExportReconciler` (`reconcile_task_result` and `reconcile_pending_exports`) retries
  interrupted or failed native parameter exports from the calibration database without
  remeasuring hardware or rerunning analysis. When configured with a `task_result_repo`, it
  writes a durable pre-write checkpoint (`pending` for `VerifiedParamsUpdater`, `unknown` for
  unverified `ParamsUpdater`) with monotonic `revision` compare-and-set and a lease-based
  `claim_expires_at` (5-minute default) on `update_native_export` (matching `revision`, `status`,
  and `attempts` so active exports are not stolen, abandoned exports become reclaimable after
  lease expiry, and task finalization never regresses a newer revision; without a repository,
  interruption protection stays with the caller). It supports `recorded_if_current`
  (verifying or catching up current database values before marking drifted writes `superseded` on
  verified updaters, keeping uncertain unverified writes `unknown`, and marking deleted database
  parameters `superseded` without claiming native removal) and `latest` modes (updating
  `parameter_versions` per parameter as each reaches `completed`), skips already-matching
  parameters with `verify_first`, preserves `unknown` if an exporter becomes unavailable after an
  uncertain export, runs post-write concurrent-update catch-up, validates runtime `mode` and
  backend `project_id`/`chip_id` scope, and requires `allow_unverified_retry=True` to retry
  uncertain or failed unverified writes. See
  [Calibration Data Lifecycle](https://oqtopus-team.github.io/qdash/developer-guide/workflow/calibration-data-lifecycle/#native-export-status).

- Agents connected through MCP or pi can report problems with QDash itself with
  `qdash_give_feedback`, which opens a thread in the project's Forum. Each member chooses in
  **Settings → Agent Integration** whether their own agents post after asking (the default), post
  without asking, or not at all, and `QDASH_MCP_FEEDBACK=0` turns it off for the deployment. A
  repeated report joins the unresolved thread of the same problem, which counts it, instead of opening
  another; the Forum list has an **Agent feedback** filter and shows the count as a badge such as
  **×3**. See
  [Agent feedback](https://oqtopus-team.github.io/qdash/user-guide/agent-integration/#agent-feedback).
- The MCP server logs one JSON line per tool call with its outcome, error category, duration,
  response size, and whether data was left out, never its arguments or results. Calls of a Code Mode
  script are separate events. A feedback report from an MCP session carries the same facts about its
  latest calls. `QDASH_MCP_TELEMETRY=0` turns both off. See
  [Tool call telemetry](https://oqtopus-team.github.io/qdash/user-guide/agent-integration/#tool-call-telemetry).
- QDash counts the MCP tool calls of each project per hour for 90 days, without who called, unless
  `QDASH_MCP_TELEMETRY=0`. A project's owners can ask their agent to review them with the
  `mcp-usage-review` skill: the read-only `qdash_get_mcp_usage_summary` (`GET /mcp-usage/summary`)
  ranks tools by errors, truncated results, and oversized responses, and `qdash_list_forum_posts` can
  list only agents' reports. System administrators can also inspect totals, UTC time-series charts,
  and a sortable tool breakdown across all projects or one project in **Admin → MCP Usage**
  (`GET /admin/mcp-usage/summary` and `GET /admin/mcp-usage/timeseries`). See
  [Review MCP usage](https://oqtopus-team.github.io/qdash/user-guide/agent-integration/#review-mcp-usage).
- Releases after v1.12 attach `qdash-deploy_X.Y.Z.tar.gz` and its checksums to the GitHub Release: the
  Compose files, an `.env.example` that pins `QDASH_VERSION` to the release, and the Quantum Machines,
  Qibocal, and Tergite overlays. The host needs only Docker with Compose. To update, extract the new
  bundle over the installation, which keeps `.env`, `config.d/`, and `data/`, and set `QDASH_VERSION`
  in `.env`. `deploy/compose.yaml` and the `deploy/compose.*.yaml` overlays remain downloadable one by
  one during the transition and are now generated with `mise exec -- ./scripts/generate.sh generate-deploy-bundle`; edit the root
  `compose.yaml` or `plugins/qdash-<name>/deploy/compose.yaml` instead. The LabOne Q and Qblox backends
  build from a checkout and are not in the bundle.
- `Taskfile.yaml` and `go-task` are removed. Repository tasks now run through `mise run <task>`
  (`mise tasks` lists them) on the host, or directly through `./scripts/ci.sh`,
  `./scripts/generate.sh`, `./scripts/deploy.sh`, and `./scripts/compose.sh` (including in the
  DevContainer where `mise` is not installed).
- Plugin SDK contract 1.4.0 adds `resolve_plugin_data_dir()`, which gives each plugin a
  mutable data directory: the plugin's own variable, such as `CONFIG_PATH`, when it names an
  existing path, then `$QDASH_HOME/data/plugins/<plugin id>`, then the container or repository
  path. The Qubex plugins require 1.4.0 and resolve their configuration tree through it. Plugins
  built for 1.0.0 to 1.3.0 keep loading unchanged.
- Configure one plugin per file with `plugins/<plugin id>.yaml` in the configuration override
  directory, merged over that plugin's entry in `app/plugins.yaml`. `qdash server config view`
  shows each plugin's settings by name, and `validate` reports a plugin file that cannot load
  and a `config` that the plugin's `config_schema` rejects, without quoting values.
- A `default_backend` in `app/plugins.yaml` that is certainly not installed gives way, with a
  warning, to the first installed backend. `DEFAULT_BACKEND` is always used as set.
- Move calibration results between Docker Compose and `qdash server start` by copying the database
  and the calibration data directory: new results record the paths of their figures and raw data
  relative to `CALIB_DATA_PATH`. Results recorded with absolute paths keep working without a
  migration. The API returns the paths as stored, so a script that opened them as local files must
  join new ones to its calibration data directory; QDash 1.11.0 cannot open the new paths.
  Reanalysis, manual correction, and the agent now open only figures inside the calibration data
  directory, as downloads already did; a symlink there that leads outside is refused.
- Try QDash without Docker, as a preview: `pip install qdash-app` and `qdash server start`, or `uvx
  qdash-app server start --ephemeral`, create a local admin with a generated password. `qdash server
  start --demo` adds the `demo-16q` chip on the `qubex_emulator` backend, which runs the Qubex
  calibration tasks on a simulator; it needs the `qdash-app[emulator]` extra and the `qubex`
  library, so until `qubex` is on PyPI it runs from a QDash checkout, and without the plugin it
  exits before starting any service. `--dev` reloads the API on source changes in a checkout and
  runs the web UI's Vite dev server with hot reload; `--demo --dev --ephemeral` gives each worktree
  an isolated demo on its own ports. A managed Caddy 2.11.9 serves the web UI, the API, and the
  Prefect UI at `/prefect`, for signed-in users, from one port with the Docker Compose Caddyfiles;
  `--caddy-path` (`QDASH_CADDY_PATH`) names an installed one and `--no-proxy` starts none. It also
  serves the remote MCP endpoint at `/mcp` with the standalone `qdash-mcp` binary of the same QDash
  release, downloaded and checked at the first start; `--mcp-path` (`QDASH_MCP_PATH`) names another
  binary, `--mcp-port` sets its port, `--no-mcp` starts none, and `QDASH_MCP_URL` or
  `PI_AGENT_RUNTIME_URL` names a server to use instead. With a model credential such as
  `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, or `GEMINI_API_KEY` in `<home>/.env` or the shell, it runs
  the Agent Runtime for the AI features, and for `/mcp` in place of `qdash-mcp`, from the
  standalone `qdash-agent-runtime` binary of the same release; `--agent-path`
  (`QDASH_AGENT_RUNTIME_PATH`) names another binary, `--agent-port` sets its port, and `--no-agent`
  starts none. The agent's shell and files still need Docker Compose. The web UI turns off the controls that need
  a service the server lacks, such as the Agent or the metric script runner, and shows the reason;
  with Docker Compose it does so for the Agent until the `agent` profile has started once. The
  server is published on PyPI as `qdash-app` until the `qdash` name is available; it installs the
  `qdash` Python package and the `qdash` command, plus a `qdash-app` alias. Docker Compose remains
  the production path.
- Scripts and agents can run a local instance: `qdash server start --detach` returns once every
  service is ready, `--json` and `--ready-file` report its URLs, ports, and paths without
  credentials, and `qdash server exec -- <command>` runs one command against an instance that it
  stops afterwards. `qdash server status --json` and `qdash server logs` inspect an instance, and
  `qdash server dev-token` prints an API token of a loopback `--dev --ephemeral` one.
  `--demo-seeded` adds made-up metrics, executions, and task results to the demo chip. In a
  checkout, `mise run dev-agent` starts such an instance in the background, and `mise run dev-api`
  starts only the API with the demo chip and without results (`--demo`).
- `qdash server init` creates the home of a local instance without starting it:
  `config.d/{plugins,app,domain/topologies,agent}` (preserving an existing legacy
  `config.d/copilot/` directory when present), and a `.env` (mode `0600`) with `ENV`,
  `DEFAULT_BACKEND`, `QDASH_PORT`, an optional `CLIENT_URL`, and commented sections mirroring
  `.env.example` (`DEFAULT_THEME`, Qubex, AI Agent, Slack, tuning, and integrations);
  `--backend qubex` also writes a commented `config.d/plugins/qubex.yaml` and creates
  `data/plugins/qubex/` when using the default local path. First-time `mise run lab` setup
  scaffolds the same layout before installing `<home>/venv/` and starting the instance (pass
  `--init-only` to stop before starting), and its Qubex configuration auto-detection checks
  `<repo>/config/qubex-config` ahead of a sibling `qubex-config/` and
  `<repo>/data/plugins/qubex`. `qdash server init` keeps existing files unless `--force`, asks
  for the values on a terminal unless `--non-interactive`, and prints the configuration path
  summary with the `qdash server config validate` and `qdash server start` commands to run next.
  A persistent instance reads `<home>/.env`, named and placed as in a Docker Compose project,
  without `--env-file`, in `qdash server start`, `qdash server config view`, and
  `qdash server config validate`, when the file exists; `--no-env-file` skips it, `--ephemeral`,
  `--demo`, and `--external` never read it, a broken file stops the command, and the `.env` of
  the current directory is never read unless that directory is the home. The managed native
  worker sets `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`,
  `NUMEXPR_NUM_THREADS`, `QDASH_MONGO_MAX_POOL_SIZE`, `QDASH_MAX_PARALLEL_WORKERS`, and
  `QDASH_SKIP_FIGURE_PNG_EXPORT` to the same default values as `compose.yaml` when unset or
  blank (empty or whitespace-only), while honoring non-blank `.env` or shell overrides.
- A local instance can use an Agent Runtime container: with `PI_AGENT_RUNTIME_URL` and
  `AGENT_RUNTIME_TOKEN_FILE` (or `AGENT_RUNTIME_TOKEN`) set, the AI features turn on and the
  managed Caddy routes `/mcp` to that runtime; without them the managed Agent Runtime or
  `qdash-mcp` serves both. `qdash server config validate` rejects a `PI_AGENT_RUNTIME_URL` that is not an
  `http://` or `https://` root address and a missing token file, and warns about an address
  without a credential or a credential without an address.
- `RuntimeCapabilities` (`GET /config/all` and `qdash server config view --json`) now includes
  `agent_sandbox`, reporting whether the Agent's isolated workspace (shell and file tools) is
  configured via `AGENT_SANDBOX_SOCKET` (or legacy `AGENT_EXEC_SOCKET`, when `AGENT_SANDBOX_SOCKET`
  is unset). When the Agent Runtime is available without a sandbox, `qdash server start` lists the
  missing workspace in its services table, and the Chat UI keeps chat usable while showing an
  expandable notice above the composer and omitting workspace-only claims from empty-state and
  branch hints.
- The API and worker images install same-commit wheels of QDash, built by the root
  `Dockerfile` (`api`, `worker-base`, and `worker` targets), instead of source copies on
  `PYTHONPATH`. The GHCR image names stay `qdash-api`, `qdash-workflow`, and
  `qdash-worker-base*`. See
  [Container Images](https://oqtopus-team.github.io/qdash/developer-guide/wheel-images/).

## 1.12.0

QDash 1.12.0 moves backends, calibration tasks, and Slack notifications into plugins built on
`qdash-plugin-sdk`, stores saved flows in MongoDB, and publishes prebuilt images with a
`deploy/compose.yaml` bundle, as a preview, for installations without a source checkout. Read
every item below before updating; the [System Updates](https://oqtopus-team.github.io/qdash/user-guide/system-updates/)
guide has the procedures.

### Breaking changes and upgrade requirements

#### MongoDB stays at the release in `.env`

QDash 1.12.0 does not pin MongoDB 9.0 in `compose.yaml`, which withdraws the notice in the 1.11.0
release notes. `compose.yaml` and `deploy/compose.yaml` start the release that `MONGO_VERSION` in
`.env` names, and the update never changes it. Keep `MONGO_VERSION` at the release that wrote your
data; the `9.0.8` in `.env.example` is for a new installation with empty data. Upgrade MongoDB
separately with the [MongoDB upgrade guide](https://oqtopus-team.github.io/qdash/user-guide/mongodb-upgrade/).

#### `fake` backend renamed to `qubex_emulator`

The `fake` backend is now the `qubex_emulator` backend of the `qdash-qubex-emulator` plugin. Set
`DEFAULT_BACKEND=qubex_emulator` in `.env`. Keep `ENV` unchanged, so Compose keeps using the
existing project's Docker volumes. `task deploy`, `task deploy-local`, and `task deploy-image` stop
before starting anything while `DEFAULT_BACKEND` is `fake`.

#### Backends and tasks move into plugins

- Rename `config/app/backend.yaml` to `config/app/plugins.yaml`, in `config/` and in the
  configuration override directory. The services refuse to start while a directory has only the
  old file, and the deploy tasks check `config/` before starting anything.
- A backend with a `tasks` list in `plugins.yaml` still exposes only the listed tasks. If you
  copied a custom list from `backend.yaml`, tasks added in this release stay hidden until you add
  them; a backend without a list exposes every task it defines.
- Remove `CALIB_TASKS_PATH="./src/qdash/workflow/calibtasks"`, which the 1.11.0 `.env.example`
  set, from `.env`. That directory no longer holds the built-in tasks, so the setting would hide
  them. Set `CALIB_TASKS_PATH` only to a directory of your own tasks, or add custom tasks with
  `CALIB_TASKS_EXTRA_PATHS`. The deploy tasks refuse the old value, and an API started with
  `docker compose up` ignores it with a warning.
- Qubex is the `qdash-qubex` plugin, and the `qdash.workflow.engine.backend` package is gone.
  Custom tasks and adapters that imported `qdash.workflow.calibtasks.qubex.*` or
  `qdash.workflow.engine.backend.*` must import `qdash.plugin_sdk` (for example `BaseBackend`)
  or the plugin modules, such as `qdash_qubex.tasks` and
  `qdash_qubex.backend.adapter:QubexBackend`.
- `qdash.workflow.calibtasks` no longer re-exports `BaseTask`, `PreProcessResult`,
  `PostProcessResult`, `RunResult`, or the built-in tasks. Import the task contract from
  `qdash.plugin_sdk`.

#### Slack notifications move to the `qdash-slack` plugin

- Rename `SLACK_BOT_TOKEN`, `SLACK_CHANNEL_ID`, `SLACK_AGENT_CHANNEL_ID`, and
  `SLACK_WEBHOOK_URL` to `QDASH_SLACK_BOT_TOKEN`, `QDASH_SLACK_CHANNEL_ID`,
  `QDASH_SLACK_AGENT_CHANNEL_ID`, and `QDASH_SLACK_WEBHOOK_URL`.
- `SLACK_FORUM_CHANNEL_ID` has no replacement: Forum events post to the main channel.
- `SLACK_FORUM_NOTIFICATION` and `SLACK_AGENT_NOTIFICATION` are gone. Once Slack is configured,
  the plugin posts `task.failed`, `parameters.updated`, the Forum events, and the agent events by
  default, and an unset or empty `QDASH_SLACK_EVENTS` selects those defaults.
- If both switches were off, keep Slack silent by leaving `QDASH_SLACK_WEBHOOK_URL`,
  `QDASH_SLACK_BOT_TOKEN`, and `QDASH_SLACK_CHANNEL_ID` unset (remove the old `SLACK_*` variables
  instead of renaming them, and set no credentials under the `slack` plugin's `config` in
  `config/app/plugins.yaml`), or disable the plugin with `plugins: {slack: {enabled: false}}` in
  `config/app/plugins.yaml`.
- If either switch was on, list its events in `QDASH_SLACK_EVENTS`. With both on, set
  `QDASH_SLACK_EVENTS=forum.post.created,forum.reply.created,forum.status.changed,agent.intervention,agent.session`;
  with one on, keep only the three `forum.*` events or `agent.intervention,agent.session`.

#### Saved flows move into MongoDB

When the API starts, the `import-user-flows-to-mongodb-v1` migration copies the source of each
saved flow from `src/qdash/workflow/user_flows/` into MongoDB. Only the source stack mounts those
files, so a source deployment that moves to the prebuilt images does it in two steps: first
deploy 1.12.0 from the checkout (`task deploy` or `task deploy-local`), then confirm in the
`migration_ledger` collection that the migration is `completed` with `stats.files_missing` of 0
before switching. A run that misses a file stays `incomplete` and runs again at the next start.

The migration copies a flow's source unchanged. A saved flow that still imports a pipeline spec
version 2 step class (`OneQubitCheck`, `OneQubitFineTune`, `CustomOneQubit`,
`TwoQubitCalibration`, or `CustomTwoQubit`) fails with an `ImportError` that names its
replacement; change it to `OneQubit` or `TwoQubit` as described in
[Migrating from version 2](https://oqtopus-team.github.io/qdash/developer-guide/workflow/calibration-pipeline/#migrating-from-version-2)
and save it again in QDash. Import `BaseTask` and its result types from `qdash.plugin_sdk`
instead of `qdash.workflow.calibtasks`.

#### Compose services removed or renamed

The `ui`, `deployment-service`, `calibration-migration`, `mongo-express`, and
`agent-runtime-auth` services are gone: Caddy serves the UI, and the API applies migrations when
it starts. `agent-exec` is now `agent-sandbox`, with new, empty volumes. Remove these services from
`compose.override.yaml`, deploy with `--remove-orphans` (the deploy tasks pass it), and remove the
`agent-exec-workspace` and `agent-exec-socket` volumes when you no longer need their files.

#### API and SDK changes

Regenerate or update API clients:

- `retryAgentInterventionNotification`
  (`POST /agent-sessions/{session_id}/interventions/{intervention_id}/notification/retry`) is
  removed, with the `notification` field of `AgentInterventionResponse`, the
  `start_notification` and `end_notification` fields of `AgentSessionResponse`, and their
  notification schemas.
- `CalibrationExperimentMeasurement` replaces `gate_fidelity`, `gate_time_ns`,
  `cr_duration_ns`, and `cr_amplitude` with `measurements`, a map of output parameter names to
  values.
- `SettingsResponse` drops `slack_channel_id`, and `ValidatePipelineResponse` drops
  `migrated_spec`. `BackendConfigResponse.default_backend` is now always present.

#### Rolling back

Database migrations of 1.12.0, including the saved-flow import, are not reversed. To return to
1.11.0, restore the database backup taken before the update together with the earlier
`compose.yaml` and `.env`; an earlier release may not read the migrated data.

### Deployment and plugin highlights

- Run QDash from multi-architecture images on GHCR with `deploy/compose.yaml` and
  `deploy/.env.example`, without a source checkout; `task deploy-image` runs them from a checkout.
  Prebuilt image deployment is a preview: use it for staged testing, and
  keep production and laboratory hardware installations on a source checkout (`task deploy` or
  `task deploy-local`).
- Build backend, task, and notification plugins on the published `qdash-plugin-sdk`, with a
  conformance kit, plugin-contributed topologies, metrics, units, and Prefect work pools.
- Run QDash and its plugins on Python 3.13.

## 1.11.0

QDash 1.11.0 introduces calibration sessions, renames Copilot surfaces to Agent, and ships
self-contained Python and TypeScript SDKs. It also expands agent-guided calibration, spectroscopy
analysis, and bring-up workflows.

### Breaking changes and upgrade requirements

#### MongoDB 9.0 upgrade reminder

> [!WARNING]
> **If your deployment has not yet upgraded MongoDB to 9.0**, complete the upgrade before
> QDash v1.12.0. QDash v1.11.0 keeps `MONGO_VERSION` configurable in `.env`, while QDash v1.12.0
> will pin the MongoDB image to 9.0 in `compose.yaml`. Updating after that pin takes effect
> without migrating data first can prevent MongoDB from starting.

Before deploying QDash v1.11.0, set or keep `MONGO_VERSION` in `.env` at the exact MongoDB release
currently running. Then schedule a maintenance window to upgrade to MongoDB `9.0.8` or later and
set feature compatibility version (FCV) `9.0` by following the
[MongoDB upgrade guide](docs/user-guide/mongodb-upgrade.md). QDash does not upgrade MongoDB
automatically.

#### Copilot renamed to Agent

Copilot configuration paths, environment variables, and API routes now use `agent` naming:

- Move custom files from `config/copilot/` to `config/agent/`.
- Rename `QDASH_COPILOT_PROFILE` to `QDASH_AGENT_PROFILE`. If you set `COPILOT_CONFIG_PATH`,
  rename it to `AGENT_CONFIG_PATH` and point it at the moved file.
- Update external clients calling `/copilot/` to `/agent/`; old routes have no aliases.

Saved chats and instructions remain intact. See
[System Updates](docs/user-guide/system-updates.md#prepare-the-update).

#### Coordinated upgrade for calibration sessions

Calibration runs are now grouped into calibration sessions. For the first deployment with
calibration sessions, stop new requests and external writers, let running work finish, and replace
all API instances, UI, `agent-runtime`, and workers with v1.11.0 together before reopening access.
Mixed versions can ignore session or retry fields and start unrecorded work. Follow the
[coordinated upgrade and rollback procedure](docs/user-guide/operations.md#upgrade-calibration-session-support).

#### Self-contained SDKs and profile configuration

The Python and TypeScript SDKs are now self-contained packages with shared TOML profile
configuration:

- If your `config.toml` still uses nested `[profiles.<name>]` tables, back it up and change headers
  such as `[profiles.local]` to top-level `[local]` tables (keeping `default_profile` before the
  tables) before using the updated SDK or standalone `pi-qdash`. See
  [Python SDK profiles](docs/reference/clients/python.md#profiles).
- When both `config.toml` and `config.ini` exist, standalone `pi-qdash` prefers `config.toml`
  for file-based connections. Verify the active project with `/qdash-config` before starting a
  calibration, and keep `config.ini` for legacy clients.

Back up the stopped `agent-runtime-state` volume before upgrading `agent-runtime` if you want to
preserve rollback compatibility for saved conversations.

### Agent and collaboration highlights

- Run bounded [agent calibrations](docs/user-guide/agent-calibration.md) with automatic Forum
  intervention threads, slash skill commands, and guided ZX90 optimization.
- Follow agent progress updates, work history, and live chat turns across windows, share agent chat
  snapshots within projects, and download chat transcripts.
- Reanalyze spectroscopy results offline with inline figures, expose calibration builders in Code
  Mode, and select DeepSeek models alongside unavailable-model filtering.
- Upgrade the Pi runtime to 1.7.0 with image fitting support.

### Workflow and calibration highlights

- Group calibration runs into automatic calibration sessions with unified **Execution** navigation
  and session audit views.
- Publish transmon energy metrics from FH chevron, add scoped CR and ZX90 parameter controls, and
  export readout classifiers as NetCDF artifacts.
- Execute reviewed calibration plans by reference, create chips from existing configuration in the
  UI, and align the Prefect server image with `3.9.5`.

## 1.10.0

QDash 1.10.0 introduces explicit task calls, project-shared calibration state, and a Pi-based
AI runtime. It also improves execution planning, result inspection, and parameter provenance.

### Breaking changes and upgrade requirements

#### Workflow authoring

Old flows cannot run unchanged with the new workflow syntax. **After deployment**, either
create a new flow from a [current template](docs/user-guide/creating-workflows.md), or enable
[AI assistance](docs/user-guide/setup/ai.md) and update an existing flow:

1. Open the flow's file on the **Workflow** page.
2. In the AI chat on the right, ask: **“Rewrite this workflow using the latest syntax.”**
3. Review the proposed changes, select **Apply to editor**, and save the flow. Test it on the
   Fake backend before running it on hardware.

The new syntax uses explicit `TaskCall` objects and per-call settings. See
[Task Calls](docs/developer-guide/workflow/task-calls.md).

#### AI configuration

Copilot now uses the Pi-based `agent-runtime`, started by the standard Compose stack.
Replace the former shared model and `review.yaml` configuration with
`config/copilot/chat.yaml` and `config/copilot/evaluation.yaml`. Configure the
`OPENAI_COMPATIBLE_BASE_URL_*` and `OPENAI_COMPATIBLE_API_KEY_*` environment variables separately
for `CHAT` and `EVALUATION`; custom base URLs include `/v1`. Calibrations can run without AI.
See [AI setup](docs/user-guide/setup/ai.md) and
[model configuration](docs/developer-guide/agent/model-configuration.md) (documents the current
`config/agent/` layout).

For an existing Pi deployment, back up the stopped `agent-runtime-state` volume before upgrading:
conversation migrations can prevent an older runtime from reading it.

#### MongoDB pinning and automatic calibration migration

> [!IMPORTANT]
> **Before QDash deployment**, set `MONGO_VERSION` in `.env` to the actual MongoDB version
> currently running. **After QDash v1.10.0 deployment**, upgrade MongoDB to 9.0 by following
> the [MongoDB upgrade guide](docs/user-guide/mongodb-upgrade.md), including its required
> intermediate versions and feature compatibility version (FCV) steps. QDash does not upgrade
> MongoDB automatically.

Back up existing data before deployment; see [System Updates](docs/user-guide/system-updates.md).
Calibration data migrates automatically during deployment.

#### Calibration writes and result history

A saved measurement is distinct from an accepted calibration value. Normal workflow calls write
calibration values by default; single-task quick runs default to measurement-only.
Use `update_calibration_parameters=False` to retain results without replacing accepted values
or later tasks' inputs. Accepted updates also attempt Qubex file synchronization; a file-sync
failure does not roll back the database update.

Review result write-status labels and use **Calibration DB → Modify parameters** for reviewed
manual imports. See [data and provenance](docs/user-guide/data-and-provenance.md) and the
[frequency parameter policy](docs/developer-guide/workflow/frequency-parameter-policy.md)
when updating custom flows.

- **Service access:** Caddy now publishes the shared `UI_PORT` entry point; direct API and Prefect
  connections use `/api` and `/prefect`, and databases no longer publish host ports.
  See [direct service access](docs/user-guide/system-updates.md#check-direct-service-access).

### Workflow highlights

- Plan directed coupling targets or validated manual rounds, and preview execution before running.
  See [manual rounds](docs/user-guide/manual-execution-rounds.md).
- Override targets per run, organize saved workflows, and explore expanded Chevron and EF/GEF tasks.
- Test workflows without hardware using the [Fake backend](docs/user-guide/first-calibration.md).

### AI highlights

- Investigate execution logs and results with contextual chat and a persistent workspace.
- Evaluate plots from the chip view with separate [evaluation progress](docs/user-guide/ai-evaluations.md).
- Use [agent calibration](docs/user-guide/agent-calibration.md) with scoped targets, action budgets,
  candidate validation, and explicit commits of accepted results.

### Data and collaboration highlights

- Share project calibration state while retaining execution attribution and project permissions.
- Follow parameter **Lineage** and inspect call identities, parameter changes, and figure previews.
- Review project activity, upcoming runs, and calibration coverage from Home and dashboards.

The release change set is tracked in [PR #1527](https://github.com/oqtopus-team/qdash/pull/1527).
