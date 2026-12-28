---
name: qubex-tasks
description: >
  Add, modify, or review calibration tasks and flow templates in plugins/qdash-qubex/.
  Use whenever creating or updating a QubexTask subclass, parameter definition, task
  registration, flow template, or templates.json entry. Covers static task-catalog
  constraints, API-layer import isolation, _runtime/ and batch helpers, catalog
  regeneration, and focused verification.
---

# Qubex Tasks and Flow Templates

Keep `plugins/qdash-qubex/` tasks and flow templates aligned with the static task catalog,
API-layer import boundaries, and shared Qubex runtime helpers. For the full plugin SDK
contract, read `docs/src/content/docs/developer-guide/workflow/plugins/backends-and-tasks.mdx`
and `docs/src/content/docs/developer-guide/conventions/units.mdx`.

## Static Catalog and Import Boundaries

The QDash API never imports `qdash_qubex.tasks`; it reads the generated
`src/qdash_qubex/task_catalog.json` produced by statically parsing the task sources.

- Declare every shared calibration parameter in `src/qdash_qubex/params.py` as a module-level
  `name = ParameterDef(...)` call with literal arguments.
- Declare `name`, `task_type` (`"qubit"`, `"coupling"`, `"global"`, or `"system"`),
  `documentation: ClassVar[TaskDocumentation]`, `input_spec`, `run_spec`, and `output_spec`
  directly on each concrete `QubexTask` subclass.
- Only use the two parameter spec helpers recognized by `src/qdash_qubex/task_catalog_helpers.py`:
  `readout_duration_run_parameter()` and `**required_rabi_normalization_inputs(...)`. Do not
  hide spec declarations behind unrecognized factories, or the static catalog will drop their
  metadata.
- Keep API-imported modules (`params.py`, `task_catalog_helpers.py`, `units.py`, `manifest.py`,
  `config/`) free of `qubex`, `qxcore`, `prefect`, `qdash.api`, `qdash.workflow`,
  `qdash_qubex.backend`, and `qdash_qubex.tasks` imports. `tests/test_api_layer_isolation.py`
  enforces this in a fresh interpreter.

## Writing a `QubexTask`

Subclass `QubexTask` from `qdash_qubex.tasks.base` under `src/qdash_qubex/tasks/<category>/`.

- **Inputs and run parameters**: read values through `self.inputs[params.<name>]`,
  `self.run_int(...)`, `self.run_float(...)`, `self.run_sweep(...)`,
  `self._run_optional_float(...)`, and `self._run_float_list(...)`.
- **Context restoration**: let `QubexTask.prepare_run` restore Rabi, EF Rabi, 1Q pulse, and CR
  context into Qubex from the declared `input_spec` (including `readout_duration` validation).
- **Temporary session overrides**: never mutate `exp.params` directly. Wrap hardware calls in
  `with self.session_overrides(backend, readout_amplitude=..., control_amplitude=..., frequencies=...):`
  or `with self._apply_parameter_overrides(backend, qid):` so state is restored on exit.
- **Saving calibration notes**: call `self.save_calibration(backend)` instead of
  `exp.calib_note.save()` so batch runs wrap write failures as `CalibrationNoteSaveError`.
- **Postprocessing**:
  - Return `self.accept(outputs=..., figures=..., warnings=...)` or `self.reject(...)` instead
    of constructing `PostProcessResult` directly.
  - Convert Qubex raw values to the declared `params.<name>` storage unit with
    `qdash_qubex.tasks._runtime.output_units` (such as `from_ns(..., Unit.us)`).
  - Preserve scientific semantics: `0` is a valid measurement, `None` means missing, and
    `bool`, `NaN`, and `Inf` must be rejected.
  - Report fit quality with `@reports_fit_r2` from `qdash_qubex.tasks._runtime.fit_quality`
    (overriding `fit_r2()` if R² is not at `result.data[label].r2`), or pass
    `quality_metrics=r2_quality_metrics(...)` when computing R² manually.
  - Wrap plot generation in `build_figures(...)` from `qdash_qubex.tasks._runtime.figures` so
    plotting errors emit warnings without discarding valid analysis outputs.
- **One-qubit batch support**: share one private measurement helper between `run()` and batch
  execution, and expose `@cached_property def batch_runner(self) -> OneQubitBatchRunner` from
  `qdash_qubex.tasks._multiplexed.one_qubit`.

## Adding or Changing a Task Checklist

1. Implement or update the task under `plugins/qdash-qubex/src/qdash_qubex/tasks/<category>/`.
2. Add any new `ParameterDef` literals to `plugins/qdash-qubex/src/qdash_qubex/params.py`.
3. Register new tasks in `plugins/qdash-qubex/src/qdash_qubex/tasks/registry.py` under the
   matching category tuple (which feeds `ALL_TASKS`).
4. Regenerate both `qdash-qubex` and `qdash-qubex-emulator` catalogs from the repository root:
   `mise exec -- ./scripts/generate.sh generate-task-catalog`
5. Add or update unit tests (and batch tests when `batch_runner` is implemented) under
   `plugins/qdash-qubex/tests/tasks/`.
6. Check whether `plugins/qdash-qubex-emulator/` needs a matching simulator or catalog update.

## Adding or Updating a Flow Template

1. Place the flow module in `plugins/qdash-qubex/src/qdash_qubex/templates/<name>.py` using
   `@calibration_flow`, `resolve_calib_context`, and `CalibrationSession.from_context`.
2. Keep `flow_name: str | None = None` in the flow signature without forwarding it to
   `session.run(...)`, require explicit targets (`mux_ids` or `qids`), and set shared
   session-scoped parameters such as `readout_duration` in `default_run_parameters`.
3. Keep `plugins/qdash-qubex/src/qdash_qubex/templates/templates.json` in sync (`id`, `name`,
   `description`, `category` in `production` / `basic` / `experimental`, `backend: "qubex"`,
   `filename`, `function_name`).
4. Add or update template tests under `tests/qdash/workflow/` and verify
   `tests/qdash/api/services/flow/test_templates.py`.

## Verification

Run focused checks from the repository root during development (then run the full
`mise run check` before pushing, per `AGENTS.md`):

```bash
mise exec -- ./scripts/generate.sh generate-task-catalog
mise exec -- uv run --no-sync pytest plugins/qdash-qubex/tests -q -n auto --dist loadgroup
mise exec -- uv run --no-sync pytest tests/qdash/api/lib/test_task_catalog_manifest.py tests/qdash/api/services/flow/test_templates.py -q
mise exec -- uv run --no-sync ruff check plugins/qdash-qubex
mise exec -- sh -c 'cd plugins/qdash-qubex && uv run --project ../.. ty check src tests'
```
