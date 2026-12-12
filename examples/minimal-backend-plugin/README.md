# qdash-minimal-backend

`qdash-minimal-backend` is the smallest complete QDash backend plugin, meant to be copied as the
starting point for connecting your own control software. It adds the `minimal_lab` backend, which
drives an in-memory mock controller, two calibration tasks, a chip topology template, and task
knowledge for the QDash agent. Every module imports only the Python standard library and
[`qdash-plugin-sdk`](../../sdks/plugin-python/README.md), so the package installs and tests
without the QDash server, NumPy, or Plotly.

| File | Holds |
| --- | --- |
| `src/qdash_minimal_backend/plugin.py` | `REQUIRED_SDK_API_VERSION`, the plugin SDK contract version; the `PluginSpec` that the `qdash.plugins` entry point publishes; and the backend's `BackendManifest` |
| `src/qdash_minimal_backend/backend.py` | `MinimalLabBackend` and the `MockController` it drives |
| `src/qdash_minimal_backend/tasks.py` | `CheckResonator`, `CheckRabi`, and `TASK_CATALOG`, the declared task catalog |
| `src/qdash_minimal_backend/topologies/minimal-2q.yaml` | A two-qubit chip topology on one MUX |
| `src/qdash_minimal_backend/knowledge/one_qubit/CheckRabi/task.md` | Task knowledge: what `CheckRabi` measures and how its plot fails |
| `tests/test_conformance.py` | The SDK conformance kit run against the plugin |

| Task | Written as | Reads | Writes |
| --- | --- | --- | --- |
| `CheckResonator` | A function, `check_resonator`, decorated with `@calibration_task` | nothing | `readout_frequency` (GHz) |
| `CheckRabi` | A `BaseTask` subclass | `readout_frequency`, 10.0 GHz when none is stored | `pi_amplitude` (a.u.) |

Both tasks return their plot as a `FigureArtifact` built from Plotly JSON, which QDash saves
without Plotly installed. A `FigureArtifact` can instead carry PNG bytes your own renderer made.

## Start your own plugin

1. Copy this directory out of the QDash repository and rename it.
2. Rename the package `qdash_minimal_backend`, the plugin id `minimal-lab` (in `plugin.py` and
   the entry point in `pyproject.toml`), and the backend name `minimal_lab` (in `plugin.py`,
   `MinimalLabBackend.name`, and each task's `backend`).
3. Replace `MockController` with the client of your control software. Keep its import inside
   `backend.py` or the task modules, never in `plugin.py`: QDash imports every plugin's spec in
   the API and the worker.
4. Replace the tasks with your own, in either style. A function suits a measurement that needs
   no task state; a subclass suits shared steps, such as `CheckRabi`'s `preprocess`, which reads
   the stored readout frequency. The QDash API cannot parse a function-built task from source,
   so the backend names `TASK_CATALOG` as its `task_catalog`, and the API imports `tasks.py` to
   list the tasks. Keep `TASK_CATALOG` listing every task the module defines; the conformance
   test fails when it does not.
5. Replace `topologies/minimal-2q.yaml` with your chip layouts. Each file's `id` must equal its
   file name without the suffix. Delete the directory and `topologies_dir_resolver` if you add
   no topology.
6. Replace `knowledge/` with what the QDash agent should know about your tasks: one
   `<category>/<TaskName>/task.md` per task, with an `## Expected plot` section. Delete the
   directory and the `KnowledgeSpec` if you ship none.
7. Keep `REQUIRED_SDK_API_VERSION` in `plugin.py` at the `qdash-plugin-sdk` contract you build
   against, and raise it only when the plugin starts using a newer contract. The `PluginSpec`
   declares it once; the backend and its manifest inherit it. QDash reads the version before it
   imports your backend, refuses a plugin built for a newer contract or another major version,
   and loads it on every later contract of the same major version.

## Advertise an optional backend feature

A feature that only some backends support, such as flux tuning, is a `BackendCapability`, not a
new required method. Define a frozen dataclass for it and list it on the manifest, which QDash
reads without connecting to the backend:

```python
from dataclasses import dataclass

from qdash.plugin_sdk import BackendCapability, BackendManifest


@dataclass(frozen=True)
class FluxTuning(BackendCapability):
    max_flux_quanta: float = 0.5


MANIFEST = BackendManifest(
    name="minimal_lab",
    capabilities=(FluxTuning(),),
)
```

When only a connected backend knows whether it supports the feature, set the `capabilities`
class attribute on the backend or override `get_capabilities()`. Code that uses the feature asks
`backend.get_capability(FluxTuning)` and handles `None`, instead of checking the backend name.

## Install and enable

Install the package in the environment of both the QDash API and the workflow worker, next to
the `qdash-plugin-sdk` that QDash already installs:

```bash
uv pip install -e path/to/qdash-minimal-backend
```

Installing it registers the plugin through its `qdash.plugins` entry point, so the backend needs
no `adapter` in `config/app/plugins.yaml`. List the tasks the UI may run:

```yaml
backends:
  minimal_lab:
    description: "Minimal lab backend (mock controller)"
    tasks:
      One Qubit:
        - CheckResonator
        - CheckRabi
```

Then check that QDash can load the plugin and find every module it names:

```bash
uv run python -m qdash.common.plugins doctor --check-modules
```

## Test

`tests/test_conformance.py` runs `qdash.plugin_sdk.testing` against the plugin. It checks the
`PluginSpec`, that importing `plugin.py` loads no QDash server module, heavy library, or the
plugin's own backend and task modules, that the manifest's topology files resolve inside their
directory, that the knowledge and the declared task catalog resolve as QDash reads them, that
`MinimalLabBackend` follows the connect and disconnect lifecycle and reports its capabilities
as a tuple, and that each task registers
and runs `preprocess`, `run`, and `postprocess` on the backend with figures QDash can save:

```bash
uv pip install -e ".[test]"
pytest
```

Add your control software's packages to `FORBIDDEN` so the test fails if `plugin.py` ever
imports them. In the QDash repository, run the same tests from this directory with
`uv run --project ../.. pytest`.
