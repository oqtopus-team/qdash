---
title: "Parameter Resolution"
---

Tasks resolve calibration inputs, experiment settings, and output publication separately.

## Parameter model contracts

| Declaration | Runtime values | Purpose |
| --- | --- | --- |
| `input_spec` | `input_parameters` | Calibration inputs and override rules |
| `run_spec` | `run_parameters` | Experiment configuration |
| `output_spec` | `output_parameters` | Measured outputs and publication targets |

Specs are immutable; each task instance creates its own runtime models. History records the
effective input and run values.

### Shared parameter definitions

Qubex tasks declare calibration inputs and outputs from the registry in
`src/qdash/workflow/calibtasks/qubex/params.py`. Each `ParameterDef` there fixes one
parameter's storage unit, value type, and description, so tasks do not repeat them.
`inputs(...)` and `outputs(...)` from `qdash.datamodel.parameter_spec` build the same
`input_spec` and `output_spec` dicts a task could write by hand:

```python
from qdash.datamodel.parameter_spec import inputs, outputs
from qdash.datamodel.task import InputParameterSpec
from qdash.workflow.calibtasks.qubex import params

input_spec = inputs(
    params.control_frequency,
    params.readout_amplitude.or_default(0),
    params.pi_duration.optional(parameter_aliases=("pi_length",)),
    control_drag_hpi_amplitude=params.drag_hpi_amplitude.role("control"),
    shots=InputParameterSpec.default_only(default=1024),
)
output_spec = outputs(
    params.qubit_frequency.publish("qubit_frequency", "control_frequency"),
    params.cr_duration.role("coupling"),
)
```

- A bare definition in `inputs(...)` is a `database_required` input. `.optional()` and
  `.or_default(default)` select the other database resolutions, and `.required()` keeps the
  default resolution; all three accept the `InputParameterSpec` override and bound fields.
- A keyword entry publishes the input under the keyword and reads the definition's name from
  the database, so `control_drag_hpi_amplitude=` sets `parameter_name="drag_hpi_amplitude"`.
- `.role(...)` sets `qid_role` and `.with_description(...)` replaces the shared description
  for one task. Outputs also accept `.publish(*targets)` and `.with_default(default)`.
- Duplicate keys raise `ValueError`; an output-only modifier on an input, or the reverse,
  raises `TypeError`.

The task catalog reads these declarations and the registry module statically, without
importing workflow code. Keep every definition a module-level `name = ParameterDef(...)`
call with literal arguments and `unit=Unit.<MEMBER>`, and reference it as
`<module alias>.<name>` from a `from ... import params` import. Tests in
`tests/qdash/workflow/calibtasks/qubex/test_params.py` require every Qubex task to declare
the registry unit and every Qubex metric in `config/domain/metrics.yaml` to agree with it.
[Unit Handling](/developer-guide/conventions/units/) lists the storage units and conversion boundaries.

## Task settings and precedence

[Task Calls](/developer-guide/workflow/task-calls/#settings) set `run`, `input`, and `update_calibration_parameters`.
Run values resolve from highest priority to lowest:

1. Call settings.
2. Internal per-task defaults from pipeline or single-task requests.
3. Legacy per-task entries in `default_run_parameters`.
4. Shared `default_run_parameters`.
5. Task `run_spec` defaults.

Only declared run names receive shared defaults. Unknown or misplaced call settings fail rather
than being ignored. Sweeps accept `sweep.linspace`, `logspace`, `arange`, `range`, and `values`;
scalar parameters still require scalars.

Qubex's `readout_duration` is session-scoped: set it in shared defaults (1024 ns when omitted).
A per-call value must agree. Spectroscopy uses its own pulse durations and does not expose this
shared setting.

Preprocessing resolves declared inputs from the database or allowed defaults, then the executor
applies permitted explicit overrides. A required database input must exist even when an override
is supplied. Forbidden overrides and batch input overrides are rejected.

### Database input units

When a Qubex task resolves a database input whose `InputParameterSpec.unit` is a frequency
or time unit, it converts the stored value into the declared unit. For example, 5000 MHz
becomes 5 GHz for a GHz input, and 25500 ns becomes 25.5 μs for a μs input. The legacy
spellings `KHz` and `us` are read as kHz and μs. A stored error is converted with its
value, so 5000 ± 20 MHz becomes 5 ± 0.02 GHz.

- A stored unit in another dimension, or one QDash does not recognize, raises `ValueError`
  and fails preprocessing.
- A value stored without a unit, a value that is not a finite number, or an input whose
  declared unit is not a frequency or time unit is used as stored.
- A record without a value resolves to the declared default, which is already in the
  declared unit, with zero error.

## Execution-level parameter policy

| Operation | Baseline | Write-back default |
| --- | --- | --- |
| Normal workflow | Current calibration and task/workflow settings | On |
| Tasks quick run | Current calibration and submitted settings | Off |
| Snapshot re-execution API | Recorded input and run values | On for single-task re-execution |

The UI's **Run again** uses a quick run prefilled with compatible historical values; it is not
snapshot restoration. **Reload** fills fields from current values, and submitted non-empty
fields are explicit overrides.

```mermaid
flowchart TD
    A[Start execution] --> B{Operation}
    B -->|Workflow or Tasks quick run| C[Resolve current DB and declared defaults]
    B -->|Re-execution| E[Load effective inputs from source history]
    C --> F[Apply input spec resolution]
    E --> G{Snapshot complete?}
    G -->|Yes| H[Selected baseline]
    G -->|No| X[Fail with missing snapshot input]
    F --> H
    H --> I{User override supplied?}
    I -->|No| J[Use selected baseline]
    I -->|Yes, allowed| K[Use user value]
    I -->|Yes, forbidden| X
```

## Snapshot re-execution

`source_task_id` selects one exact result. A `source_execution_id` lookup matches task, target,
step ID, and call ID. Ambiguous legacy results fail instead of selecting arbitrarily.
Snapshots and their exemptions propagate to every step and isolated worker.

The executor restores recorded input and run collections, merges explicit overrides, and marks
inputs resolved so preprocessing cannot reload current calibration. Missing required snapshot
inputs fail; there is no silent fallback to today's database or YAML.

### Effective-input validation

Validate numeric constraints after resolution and overrides, before measurement. Tasks must not
repair invalid effective inputs or mutate input/run collections. Only a missing value with an
explicit `database_or_default` policy may use its declared fallback.

### Single-task result re-execution

`POST /task-results/{task_id}/re-execute` restores the exact snapshot and accepts
`parameter_overrides` with `input` and `run` entries. These affect the requested task, not an
optional preceding Configure task. `POST /tasks/{task_name}/execute` starts a quick run instead;
its optional source task ID records provenance only.

## Output persistence

Write-back resolves from the call's `update_calibration_parameters`, then its per-task default,
then `True`. False retains history and artifacts but skips accepted calibration and engine-owned
backend parameter writes. Task-specific hardware side effects can still occur; see
[Cross-Resonance Tasks](/developer-guide/workflow/cross-resonance-tasks/).

Single-task execution uses a top-level `update_calibration_parameters` for the requested task
and optional Configure call. False also disables GitHub push. Agent actions send false.
Deprecated `persist_output_parameters` or nested settings are accepted only when all supplied
values agree; conflicts fail before hardware work. Migrate to the top-level field.

`force_update_params` (API `update_params`) does not enable publication by itself. Publication
must be enabled before forced backend updates can occur.
For destinations and failure ordering, see [Calibration Data Lifecycle](/developer-guide/workflow/calibration-data-lifecycle/).

## Implementation files

- `src/qdash/workflow/calibtasks/base.py`, `calibtasks/qubex/base.py`,
  `calibtasks/qubex/params.py`, and `calibtasks/qubex/input_units.py`
- `src/qdash/datamodel/parameter_spec.py` and `src/qdash/api/lib/task_catalog/parameters.py`
- `src/qdash/workflow/engine/task_parameters.py`
- `src/qdash/workflow/engine/task/snapshot_loader.py`, `input_resolver.py`, `executor.py`, and
  `backend_saver.py`
- `src/qdash/workflow/service/_internal/settings.py`
- `src/qdash/workflow/service/single_task_flow.py`

Run `task test-workflow` when changing resolution, snapshots, or publication.
