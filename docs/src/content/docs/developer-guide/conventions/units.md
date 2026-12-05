---
title: "Unit Handling"
---

QDash stores each calibration parameter as `(value, error, unit)` in a human-scale unit and
converts explicitly at every boundary, so stored data does not depend on one backend's
internal units.

```mermaid
flowchart LR
  backend["Backend native units<br/>(Qubex: GHz, ns)"] <-->|task and adapter conversion| stored["Stored value, error, unit"]
  stored -->|convert to metric unit| api["Metric and chip aggregation"]
  api -->|multiply by scale| views["UI metric views"]
  stored -->|as recorded| raw["UI raw task tables"]
```

## Canonical storage units

The registry in `src/qdash/workflow/calibtasks/qubex/params.py` fixes the storage unit of each
shared parameter. `config/domain/metrics.yaml` sets how the UI shows it: `display = stored * scale`
in the metric's `unit`.

| Parameter | Stored unit | Display |
| --- | --- | --- |
| `qubit_frequency`, `charging_energy` | `GHz` | `GHz`, scale `1` |
| `qubit_anharmonicity`, `qubit_qubit_coupling_strength` | `MHz` | `MHz`, scale `1` |
| `static_zz_interaction` | `kHz` | `kHz`, scale `1` |
| `t1`, `t2_echo`, `t2_star` | `μs` | `μs`, scale `1` |
| `x90_gate_fidelity`, `average_readout_fidelity` | `a.u.` | `%`, scale `100` |

Task-local or experimental parameters may declare a `unit` inline in their specs instead of a
registry entry.

## Unit vocabulary

`src/qdash/common/units/` owns the vocabulary and conversions:

- `Unit` in `types.py` lists every stored label; `parse_unit()` also accepts `us` and `µs`
  as `μs`.
- `convert_unit()` in `convert.py` converts through one shared `pint` registry. It raises
  `ValueError` across dimensions, and `dB` converts only to itself.
- `metrics.py` provides the metric helpers `resolve_metric_storage_unit()`,
  `can_convert_metric_unit()`, `convert_metric_value()`, and `metric_value_in_unit()`. They
  also read the legacy spelling `KHz` as `kHz`.

## Boundary responsibilities

| Boundary | Code | Rule |
| --- | --- | --- |
| Qubex task values | `calibtasks/qubex/output_units.py` | `from_ghz()` and `to_ghz()` convert between Qubex GHz and the declared unit |
| Database inputs | `calibtasks/qubex/input_units.py` | Convert the stored value and error to the input's declared unit |
| Qubex params files | `src/qdash/common/config/params_updater.py` | Write in the file's `meta.unit`; without one, frequencies in `GHz` and times in `ns` |
| `props.yaml` export | `workflow/worker/flows/push_props/processor.py` | Frequencies convert from the record's unit to `GHz`; `t*` fields from `μs` to `ns` |
| Metric aggregation | `repository/task_result_history.py`, `api/services/metrics_service.py` | Convert each record to the unit `resolve_metric_storage_unit()` derives from `metrics.yaml` |
| Chip heatmaps and averages | `repository/chip.py`, `api/services/chip/service.py` | `metric_value_in_unit()` drops values that do not convert |
| UI metric views | `TimeSeriesView/displayPoint.ts`, `hooks/useMetricsConfig.ts` | Multiply by `scale` and flag incompatible points |
| UI raw task tables | `components/features/metrics/ParametersTable.tsx` | Show the recorded value and unit |

[Parameter Resolution](/developer-guide/workflow/parameter-resolution/#shared-parameter-definitions)
covers how tasks declare registry units and how
[database inputs](/developer-guide/workflow/parameter-resolution/#database-input-units) convert.

## Invariants

- Convert from the unit stored with the record. A metric can hold records in several units,
  so a fixed factor per parameter name corrupts older records.
- Group records by `(entity, metric, unit)` in MongoDB and convert or pool the groups in
  Python with `merge_unit_average_buckets()`. Keep unit arithmetic out of aggregation pipelines
  so one conversion table serves every path.
- A record without a unit is treated as already in the target unit.
- Heatmaps, chip averages, metric summaries (`latest`, `best`, `average`), and metric history
  exclude values whose unit cannot convert to the target unit.
- The timeseries API converts compatible records and returns others with their stored unit.
  `toDisplayPoint()` marks them `unitMismatch`, which keeps them off the configured-unit chart
  axis while tables and CSV still show them.
- A point already labeled with the display unit, such as a fidelity stored as `%`, is not
  scaled again.
- `ParametersTable` does not read `metrics.yaml`. It formats non-zero values below `1e-3` in
  magnitude in scientific notation so small values keep their precision.

## Adding or changing a unit

1. Set `unit=Unit.<MEMBER>` on the `ParameterDef` in `params.py`, or on the task's inline spec.
2. Update the metric's `unit` and `scale` in `config/domain/metrics.yaml` so that `scale`
   converts the stored unit to the display unit.
3. Regenerate `src/qdash/workflow/calibtasks/task_catalog.json` with
   `task generate-task-catalog`.
4. Run `tests/qdash/workflow/calibtasks/qubex/test_params.py`, which checks task units against
   the registry and `metrics.yaml` scales against storage units, then `task test-workflow`,
   `task test-api`, and `task test-ui`.

Existing records keep their stored unit; the conversions above read them without a data
migration.
