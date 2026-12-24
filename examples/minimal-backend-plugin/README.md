# qdash-minimal-lab

A QDash backend plugin for Minimal Lab, generated against `qdash-plugin-sdk` contract
1.3.0. It runs offline against an in-memory mock controller until you wire in
your own control software.

## Layout

| Path | Purpose |
| --- | --- |
| `src/qdash_minimal_lab/plugin.py` | The `qdash.plugins` entry point: `PLUGIN` and `REQUIRED_SDK_API_VERSION`. It imports only the plugin SDK, the standard library, and `manifest.py`. |
| `src/qdash_minimal_lab/manifest.py` | `BACKEND_NAME` and `MANIFEST`, what the QDash API reads about the backend, including where its flow templates are. |
| `src/qdash_minimal_lab/backend/__init__.py` | Re-exports `MinimalLabBackend`, which the spec names as `qdash_minimal_lab.backend:MinimalLabBackend`, and `MinimalLabConfig`. |
| `src/qdash_minimal_lab/backend/config.py` | `MinimalLabConfig`, the typed configuration read from the session config and its `backend_options`. |
| `src/qdash_minimal_lab/backend/experiment.py` | `ExperimentRequest`, which a task builds for the experiment it measures; `ControllerRunner`, the generic `run(request)` interface every runner implements; and `ExperimentResult`, what a run returns. |
| `src/qdash_minimal_lab/backend/mock.py` | `MockController`, the in-memory controller a `mock://` address drives. |
| `src/qdash_minimal_lab/backend/session.py` | `MinimalLabSession`, whose one `run(request)` drives the controller through a runner its `runner_factory` builds, and `MinimalLabLease`, which claims the controller for each measurement through `ResourceLease`. |
| `src/qdash_minimal_lab/backend/runtime.py` | The only module that imports the vendor SDK, loaded only to open a real controller. Without the `backend` extra it raises an `ImportError` that names the extra. |
| `src/qdash_minimal_lab/backend/adapter.py` | `MinimalLabBackend`, the `BaseBackend` QDash drives. |
| `src/qdash_minimal_lab/tasks/base.py` | `MinimalLabTask`, the base class of the backend's tasks. `prepare_run` calls each task's `build_request` to reject an invalid run before anything is measured, and `extract_raw_data` saves each `ExperimentResult` as `PreFitRawData` before the fit. |
| `src/qdash_minimal_lab/tasks/params.py` | The backend's own `ParameterDef` registry, which the tasks build their `input_spec` and `output_spec` from. |
| `src/qdash_minimal_lab/tasks/registry.py` | `ALL_TASKS`, every task grouped by category; `tasks/__init__.py` publishes it as `TASK_CATALOG`. |
| `src/qdash_minimal_lab/tasks/one_qubit_coarse/check_t1.py` | `CheckT1`, a complete measurement task: `build_request` validates the run and builds its `ExperimentRequest` with `t1_experiment`, `run` runs that request through the session, and `postprocess` fits the `ExperimentResult`. |
| `src/qdash_minimal_lab/templates/` | The Workflow Editor flow templates and their `templates.json` index. |
| `tests/test_plugin_conformance.py` | The SDK conformance kit and the plugin's own tests. |

## Wire in your control software

1. In `backend/runtime.py`, set `VENDOR_SDK_MODULE` to your SDK's package and fill in
   `HardwareRunner.run`, dispatching each `ExperimentRequest.experiment` to your SDK's calls.
   A new task builds its own `ExperimentRequest` and adds a branch there, and in
   `MockController.run` to test it offline; the session needs no new method.
2. In `pyproject.toml`, add your SDK to the `backend` extra.
3. Set the `controller` backend option to the controller's address; a `mock://` address keeps
   the mock.

Tests pass a `runner_factory` to `MinimalLabBackend` to drive a fake runner instead, so they need
neither the SDK nor hardware.

## Add a task

A new task implements `build_request`, `run`, and `postprocess`, and joins its category's tuple
in `tasks/registry.py`. Each task writes its `run` explicitly, so the path from request to
session stays visible. Once the plugin has many tasks that each run one request the same way,
you can move that `run` into `MinimalLabTask`, so each task implements only `build_request` and
`postprocess`.

## Backend options

Set them under the backend's `options` in QDash's `config/app/plugins.yaml`:

| Option | Default | Meaning |
| --- | --- | --- |
| `controller` | `mock://minimal-lab` | Address of the controller. |
| `lock_dir` | none | Shared directory for cross-process lock files. Without it, the lease locks only within one worker process. |
| `lock_timeout_s` | `60` | Seconds a measurement waits for the controller before it fails. |

## Test

Install the plugin next to the QDash plugin SDK and run its tests:

```bash
pip install -e '.[test]'
pytest
```

## Install next to QDash

Install the package into the QDash API and worker environments, then check that QDash
finds the plugin and can import its modules. A worker that drives a real controller installs
the `backend` extra:

```bash
pip install -e '/path/to/qdash-minimal-lab[backend]'
python -m qdash.common.plugins doctor --check-modules
```
