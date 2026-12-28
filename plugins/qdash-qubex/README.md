# qdash-qubex

`qdash-qubex` is the default QDash plugin. It adds the `qubex` backend, which drives
superconducting qubit hardware through the [Qubex](https://github.com/amachino/qubex) control
library, together with the backend's manifest, the rules of its `qubex-config` file tree, and the
Qubex calibration tasks. The package is a member of the QDash `uv` workspace and `uv.lock`, so
`uv sync` in the repository installs it, and the QDash API and workflow worker images ship it.
It plugs into QDash through a `qdash.plugins` entry point like any other plugin.

## Install

The base package holds only what the API imports, and the `worker` extra adds the Qubex library
that the backend adapter and the tasks drive:

| Install | Adds | Installed by |
| --- | --- | --- |
| `qdash-qubex` | The manifest, the `qubex-config` tree rules, and the unit rules | The `qubex` extra of `qdash-app`, and `qdash-qubex-emulator` |
| `qdash-qubex[worker]` | The `qubex` library | The `worker` image of the root `Dockerfile`, when its extras include `qubex` |

QDash core does not require the package: the root `qdash` project lists it only in its `qubex`
extra. The API and workflow images install that extra unless they are
built with `--build-arg API_UV_EXTRAS=""` or `--build-arg WORKFLOW_UV_EXTRAS=""`; an image built
without it has neither plugin and serves only backends that other plugins or
`config/app/plugins.yaml` provide.

Installing the package registers the plugin through the `qdash.plugins` entry point
`qubex = "qdash_qubex.plugin:PLUGIN"`, so `config/app/plugins.yaml` needs no `adapter` or
`task_modules` entry for `qubex`. `qdash_qubex.plugin` imports only the plugin SDK and the
manifest, and its `PluginSpec` contributes one backend:

| `BackendSpec` field | Value | Registers |
| --- | --- | --- |
| `manifest` | `qdash_qubex.manifest.MANIFEST` | The backend manifest the API reads: configuration tree, parameter YAML sync, MUX layout check |
| `adapter` | `qdash_qubex.backend:QubexBackend` | The `qubex` backend of the worker |
| `task_modules` | `qdash_qubex.tasks` | The Qubex calibration tasks |

The manifest's `flow_templates_dir_resolver` returns `src/qdash_qubex/templates/`, so the
flow editor offers the Qubex templates that `templates.json` there lists only on a `qubex`
deployment.

A `config/app/plugins.yaml` renamed from an earlier release's `backend.yaml` may still set
`adapter: qdash.workflow.backends.qubex:QubexBackend`. That module no longer exists: delete the
line, or set `adapter: qdash_qubex.backend:QubexBackend` to keep an explicit entry.

## Package layout

| Module | Contents | Imports |
| --- | --- | --- |
| `qdash_qubex.manifest` | `MANIFEST`, the backend manifest | `qdash_qubex.config` and `qdash.plugin_sdk` only |
| `qdash_qubex.config` | Paths of the `qubex-config` tree, MUX mapping rules, the parameter YAML updater, new-chip setup (`chip_setup.py`), and seed import (`seed_import.py`) | No Qubex, Prefect, `qdash.api`, or `qdash.workflow` |
| `qdash_qubex.units` | Unit conversion between QDash and Qubex | Same as `qdash_qubex.config` |
| `qdash_qubex.reanalysis` | The `ReanalysisSpec` the manifest lists: the resonator and qubit spectroscopy analyzers behind the API's reanalysis endpoints | NumPy, SciPy, and Plotly, imported when the API first re-analyzes a figure |
| `qdash_qubex.analysis` | The spectroscopy estimators (`analysis/spectroscopy/`) shared by the tasks and the reanalysis, and the other Qubex fits | NumPy, SciPy, and Plotly |
| `qdash_qubex.backend` | `QubexBackend` (`adapter.py`), the `qubex` import boundary (`runtime.py`), and its session helpers | The `qubex` library, imported by `runtime.py` when a backend is constructed or a session starts |
| `qdash_qubex.tasks` | The tasks, in one package per category, and `registry.py`, which lists them | The `qubex` library |
| `templates/` | The flow templates and their `templates.json` index; a directory of source files the API reads, not a package it imports | `qdash.calibration` and `qdash.workflow`, when a flow runs |
| `chip_templates/` | The QuEL-1 and QuEL-3 `config/` files and the `params/` YAML a new chip starts from, read by `chip_setup.py` | None; data files only |
| `task_catalog.json` | The generated task catalog the API lists the Qubex tasks from | None; data file only |

Every module imports QDash only through `qdash.plugin_sdk`; it reaches the database and settings
through `qdash.plugin_sdk.get_services()`. The API imports the first three modules, and
`qdash_qubex.reanalysis` when it re-analyzes a figure. `tests/test_api_layer_isolation.py` imports them in a
fresh interpreter that refuses `qubex`, `qxcore`, `prefect`, `qdash.api`, and `qdash.workflow`,
and `tests/infra/test_architecture_boundaries.py` in the repository checks the same rule on
the source.

The `qubex_emulator` backend of [`qdash-qubex-emulator`](../qdash-qubex-emulator/README.md) reuses
the Qubex tasks and the `qubex-config` tree, so it depends on the base package even without the
`qubex` extra.

## Task catalog

The API lists the Qubex tasks from `src/qdash_qubex/task_catalog.json`, which the manifest
names through `bundled_task_catalog_resolver`. `scripts/generate_task_catalog.py` builds it by
parsing the sources of `qdash_qubex/tasks/`, and writes the emulator's catalog into
`qdash-qubex-emulator` at the same time. The API never imports the tasks. After you add,
rename, or change a task, regenerate the catalogs from the repository root:

```bash
mise exec -- ./scripts/generate.sh generate-task-catalog
```

To add a task category, create its package under `tasks/` and list its tasks in
`tasks/registry.py`.

## Develop

Run the plugin's checks from the repository root:

```bash
mise exec -- uv run --no-sync pytest plugins/qdash-qubex/tests -q -n auto --dist loadgroup
mise exec -- uv run --no-sync ruff check plugins/qdash-qubex
mise exec -- sh -c 'cd plugins/qdash-qubex && uv run --project ../.. ty check src tests'
```

`mise run test`, `mise exec -- ./scripts/ci.sh ci-test`, and `mise exec -- ./scripts/ci.sh ci-typecheck` include these tests and the type
check.
The tests replace Prefect with the same stub as the QDash tests, and the test modules import
each other by file name, for example `from test_base import ConcreteQubexTask`.
