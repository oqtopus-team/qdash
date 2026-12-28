# qdash-qubex-emulator

`qdash-qubex-emulator` adds the `qubex_emulator` backend to QDash. The backend runs the production
Qubex calibration tasks of [`qdash-qubex`](../qdash-qubex/README.md) against
`QubexEmulatorExperiment`, a Qubex-compatible pulse-level simulator, so workflows, persistence, and
result handling can be exercised without hardware. The package is a member of the QDash `uv`
workspace and `uv.lock`, so `uv sync` in the repository installs it, and the QDash API and workflow
worker images ship it.

## Install

The base package holds only what the API imports, the backend manifest and the virtual device, and
the `worker` extra adds the Qubex library and the simulation packages the simulator drives:

| Install | Adds | Installed by |
| --- | --- | --- |
| `qdash-qubex-emulator` | The manifest and the virtual device (`device.py`) | The `emulator` extra of `qdash-app` |
| `qdash-qubex-emulator[worker]` | `qdash-qubex[worker]`, with the `qubex` library | The `worker` image of the root `Dockerfile` installs the same packages |

QDash core does not require the package; an API or workflow image built with an empty
`API_UV_EXTRAS` or `WORKFLOW_UV_EXTRAS` build argument ships without it.

Installing the package registers the plugin through the `qdash.plugins` entry point
`qubex_emulator = "qdash_qubex_emulator.plugin:PLUGIN"`, so `config/app/plugins.yaml` needs no
`adapter` or `task_modules` entry for `qubex_emulator`. `qdash_qubex_emulator.plugin` imports only
the plugin SDK and the manifest, and its `PluginSpec` contributes one backend:

| `BackendSpec` field | Value | Registers |
| --- | --- | --- |
| `manifest` | `qdash_qubex_emulator.manifest.MANIFEST` | The backend manifest the API reads: the Qubex configuration tree, without parameter YAML sync |
| `adapter` | `qdash_qubex_emulator.backend:QubexEmulatorBackend` | The `qubex_emulator` backend of the worker |
| `task_modules` | `qdash_qubex_emulator.tasks` | `QubexEmulatorBringUp` |

## Tasks

The backend implements one task itself, `QubexEmulatorBringUp`, which writes the simulator's qubit
and readout parameters to calibration storage in place of a hardware bring-up. Every other task it
offers is a `qubex` task: the `qubex_emulator` section of `config/app/plugins.yaml` lists them, and
the manifest sets `inherits_tasks_from="qubex"`. After the QDash task loader has loaded the
backend's task sources, it loads the `qubex` tasks and routes each listed name to its `qubex`
class. A custom task of the `qubex_emulator` backend with the same name keeps its own class.

## Migrate from the `fake` backend

QDash releases before this plugin shipped the same backend under the name `fake`. A deployment
upgrades by renaming the backend everywhere it is configured:

- `DEFAULT_BACKEND=fake` in `.env` becomes `DEFAULT_BACKEND=qubex_emulator`.
- A `fake:` section in `config/app/plugins.yaml` becomes `qubex_emulator:`, and its `FakeBringUp`
  task becomes `QubexEmulatorBringUp`.
- A saved flow that calls `fake_calibration` or passes `backend_name="fake"` uses
  `qubex_emulator_calibration` and `backend_name="qubex_emulator"`.
- The agent validation fault switch `QDASH_FAKE_FAULT_INJECTION` becomes
  `QDASH_EMULATOR_FAULT_INJECTION`, and its file `validation/fake-fault.json` becomes
  `validation/emulator-fault.json`.

Results recorded under the `fake` backend keep that backend name.

## Package layout

| Module | Contents | Imports |
| --- | --- | --- |
| `qdash_qubex_emulator.manifest` | `MANIFEST`, the backend manifest | `qdash_qubex.config` and `qdash.plugin_sdk` only |
| `qdash_qubex_emulator.device` | The 16-qubit, 4-MUX virtual device shared by the simulator and the API's chip setup preset | Nothing outside the standard library |
| `qdash_qubex_emulator.backend` | `QubexEmulatorBackend` (`adapter.py`), validation faults (`faults.py`), and the simulator (`simulator/`) | `qdash_qubex`, and `qubex` when a session connects |
| `qdash_qubex_emulator.tasks` | `QubexEmulatorBringUp` and `registry.py` | `qdash_qubex` and `qdash.plugin_sdk` |
| `qdash_qubex_emulator/templates/` | The `qubex_emulator_calibration` flow template and its `templates.json` index, which the manifest's `flow_templates_dir_resolver` lists in the API and the user's saved flows copy | The QDash workflow, when a saved flow runs |

The API imports the first two modules. `tests/test_emulator_api_layer_isolation.py` imports them in a fresh
interpreter that refuses `qubex`, `prefect`, `qdash.api`, `qdash.workflow`, and the backend and task
packages, and `tests/infra/test_architecture_boundaries.py` in the repository checks the same rule
on the source.

## Develop

Run the plugin's checks from the repository root:

```bash
mise exec -- uv run --no-sync pytest plugins/qdash-qubex-emulator/tests -q -n auto --dist loadgroup
mise exec -- uv run --no-sync ruff check plugins/qdash-qubex-emulator
mise exec -- sh -c 'cd plugins/qdash-qubex-emulator && uv run --project ../.. ty check src tests'
```

`mise run test`, `mise exec -- ./scripts/ci.sh ci-test`, and `mise exec -- ./scripts/ci.sh ci-typecheck` include these tests and the type
check.
