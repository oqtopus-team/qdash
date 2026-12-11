# qdash-minimal-backend

`qdash-minimal-backend` is the smallest complete QDash backend plugin, meant to be copied as the
starting point for connecting your own control software. It adds the `minimal_lab` backend, which
drives an in-memory mock controller, and two calibration tasks. Every module imports only the
Python standard library and [`qdash-plugin-sdk`](../../sdks/plugin-python/README.md), so the
package installs and tests without the QDash server, NumPy, or Plotly.

| File | Holds |
| --- | --- |
| `src/qdash_minimal_backend/plugin.py` | The `PluginSpec` that the `qdash.plugins` entry point publishes |
| `src/qdash_minimal_backend/backend.py` | `MinimalLabBackend` and the `MockController` it drives |
| `src/qdash_minimal_backend/tasks.py` | `CheckResonator` and `CheckRabi` |
| `tests/test_conformance.py` | The SDK conformance kit run against the plugin |

| Task | Reads | Writes |
| --- | --- | --- |
| `CheckResonator` | nothing | `readout_frequency` (GHz) |
| `CheckRabi` | `readout_frequency`, 10.0 GHz when none is stored | `pi_amplitude` (a.u.) |

## Start your own plugin

1. Copy this directory out of the QDash repository and rename it.
2. Rename the package `qdash_minimal_backend`, the plugin id `minimal-lab` (in `plugin.py` and
   the entry point in `pyproject.toml`), and the backend name `minimal_lab` (in `plugin.py`,
   `MinimalLabBackend.name`, and `MinimalLabTask.backend`).
3. Replace `MockController` with the client of your control software. Keep its import inside
   `backend.py` or the task modules, never in `plugin.py`: QDash imports every plugin's spec in
   the API and the worker.
4. Replace the tasks with your own. The QDash API lists them by parsing `tasks.py` without
   importing it, so keep `name`, `task_type`, `documentation`, and the parameter declarations
   literal. `PostProcessResult.figures` takes Plotly figures, `FigureArtifact`s, Plotly JSON
   mappings, PNG `bytes`, or objects with `savefig()`; these tasks return none, and the
   conformance test rejects any other figure type.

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

`tests/test_conformance.py` runs `qdash.plugin_sdk.testing` against the plugin: it checks the
`PluginSpec`, that importing `plugin.py` loads no QDash server module or heavy library, that
`MinimalLabBackend` follows the connect and disconnect lifecycle, and that each task registers
and runs `preprocess`, `run`, and `postprocess` on the backend:

```bash
uv pip install -e ".[test]"
pytest
```

Add your control software's packages to `extra_forbidden_prefixes` so the test fails if
`plugin.py` ever imports them. In the QDash repository, run the same tests from this directory
with `uv run --project ../.. pytest`.
