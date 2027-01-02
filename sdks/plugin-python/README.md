# qdash-plugin-sdk

`qdash-plugin-sdk` is QDash's Bring Your Own Control (BYOC) plugin SDK. It defines the contracts
that external backend, task, target-planner, scheduling-policy, hook, route, agent-tool, and task-knowledge plugins
build against without changing QDash core.

> **Experimental.** The QDash plugin system and `qdash-plugin-sdk` are experimental. Until the
> plugin contract stabilizes, a release may change or remove SDK interfaces drastically, without
> a deprecation period or backward compatibility. Pin the QDash and `qdash-plugin-sdk` versions
> your plugin is tested against, and check `CHANGELOG.md` before you upgrade.

The package installs as `qdash.plugin_sdk` and depends only on Pydantic and `typing-extensions`,
so you can develop and unit test a plugin without the QDash server, Prefect, MongoDB, or Qubex.
QDash core imports the same base classes, so plugin tasks register directly in the worker's task
registry.

## Install

```toml
[project]
dependencies = ["qdash-plugin-sdk"]
```

Import everything from `qdash.plugin_sdk`. Do not import `qdash.common`, `qdash.datamodel`,
`qdash.workflow`, or other server modules. NumPy is optional and imported only when
`RunParameterModel.get_value()` expands `np.linspace`, `np.logspace`, or `np.arange` sweeps, or
when a raw-data model such as `PreFitRawData` validates its arrays.

## Minimal contract

A working plugin needs only a few names; everything else in `qdash.plugin_sdk` is optional.

| Contract | You must provide | Optional |
| --- | --- | --- |
| Registration | A `PluginSpec` with `id`, `name`, `version`, a literal `sdk_api_version`, and one `BackendSpec` or `TaskSpec` | `HookSpec`, `KnowledgeSpec`, and the experimental `BeforeHookSpec`, `ExporterSpec`, `ApiRouteSpec`, `AgentToolSpec`, `TargetPlannerSpec`, `SchedulingPolicySpec` |
| Backend (`BaseBackend`) | `name`, `connect()` | `disconnect()`, `version()`, a `BackendManifest`, `load_wiring_ir()`, `default_target_planner()`, and `capabilities` such as `BatchCapability`, `WiringCapability`, `ParameterExportCapability`, `ConfigSyncCapability`, `SessionModeCapability`, `BeforeTaskRunHook`, `SharedResourceCapability`, and `CalibrationNoteCapability` |
| Task (`BaseTask`) | `name`, `backend`, `task_type`, `run()`, `postprocess()` | `input_spec`, `run_spec`, `output_spec`, `documentation`, `resolve_inputs()`, `prepare_run()`, `extract_raw_data()`, and `batch_runner`, a `BatchRunner` that runs a batch of qids; without one a task runs one qid at a time |

Declare parameters with `ParameterDef`, `inputs(...)`, and `outputs(...)`; the default
`resolve_inputs()` reads the declared inputs from stored calibration, and an override can use
`resolve_database_inputs(...)` and leave the result in `input_parameters`. `run()` returns a
`RunResult`, and `postprocess(backend, qid, run_result)` returns a `PostProcessResult`. A backend can ship its own `BaseTask` subclass that
implements the shared lifecycle steps, so each task only declares its parameters and its
measurement.

## Raw data

QDash saves the data a task measured before `postprocess()` runs, so it survives a failed fit.
Return it from `extract_raw_data()` as `PreFitRawData` (or another `NetCDFDataModel`) for NetCDF,
or as a `RawDataFile` for any other format; the default returns nothing. The raw-data types are
experimental, so their shape may still change in a minor release.

```python
import numpy as np

from qdash.plugin_sdk import PreFitRawData


class CheckResonator(MyLabTask):
    def extract_raw_data(self, backend, qid, run_result):
        sweep = run_result.raw_result
        return [
            PreFitRawData(
                target=sweep["qubit"],
                data=np.asarray(sweep["signal"]),
                axes={"frequency_ghz": np.asarray(sweep["frequency"])},
                source_type="my_lab.resonator",
            )
        ]
```

A `RawDataFile` holds bytes, JSON, a copy of an existing file, or a writer callable, and QDash
stores it under its `extension`:

```python
from qdash.plugin_sdk import RawDataFile

RawDataFile.from_json({"shots": [0, 1, 1]})
RawDataFile.from_path(run_dir / "result.h5", media_type="application/x-hdf5")
RawDataFile.from_writer(extension="npz", writer=lambda path: np.savez(path, signal=signal))
```

The conformance kit writes every returned item to a temporary file, as QDash does: a
`RawDataArtifact` such as `RawDataFile` through `write()` with its `extension`, and any other
item as NetCDF. It fails an item whose writer leaves no non-empty regular file. When `netCDF4`
is not installed, it skips the NetCDF write for items that need it, so install `netCDF4` in the plugin's test environment (it stays
optional at run time) to exercise serialization. Pass
`require_raw_data=True` to `run_plugin_conformance(...)` or `assert_task_conforms(...)` when every
task measures, so a task that returns no raw data fails. See
[Save raw data](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/backends-and-tasks/#save-raw-data)
for every item type QDash saves and the batch variant.

## Minimal plugin

Subclass `BaseBackend`, declare a `PluginSpec` in a lightweight module that imports only
`qdash.plugin_sdk`, and publish it under the `qdash.plugins` entry point group:

```python
# my_lab/backend.py
from collections.abc import Mapping
from typing import Any

from qdash.plugin_sdk import BaseBackend


class MyBackend(BaseBackend):
    name = "my_backend"

    def __init__(self, config: Mapping[str, Any]) -> None:
        self.options = dict(config.get("backend_options") or {})
        self._session: object | None = None

    def connect(self) -> None:
        from my_lab.hardware import open_session

        self._session = self._session or open_session(self.options)

    def disconnect(self) -> None:
        self._session = None

    def session(self) -> object:
        """The backend's own API for its tasks; QDash never calls it."""
        self.connect()
        return self._session
```

```python
# my_lab/plugin.py
from qdash.plugin_sdk import BackendSpec, PluginSpec

PLUGIN = PluginSpec(
    id="my-lab",
    name="My Lab",
    version="0.1.0",
    sdk_api_version="1.0.0",
    backends=(
        BackendSpec(
            name="my_backend",
            adapter="my_lab.backend:MyBackend",
            task_modules=("my_lab.tasks",),
        ),
    ),
)
```

```toml
# pyproject.toml
[project.entry-points."qdash.plugins"]
my-lab = "my_lab.plugin:PLUGIN"
```

Once installed in the API and worker environments, QDash discovers the backend and its tasks
without requiring a `config/app/plugins.yaml` entry.

## Trust and contract stability

`qdash.plugin_sdk` is a dependency and contract boundary, not a security sandbox: plugins run
in-process in the QDash API and workflow worker with full process permissions. Install only
plugins you trust.

`PLUGIN_SDK_API_VERSION` versions the contract over `qdash.plugin_sdk.__all__`. While the SDK is
experimental, any release may remove or change a name without a deprecation period. Once the
plugin contract stabilizes, it follows Semantic Versioning: releases within a major version are
additive, and removals happen only in the next major version after at least one minor release of
`DeprecationWarning`. Pin `sdk_api_version` as a literal on `PluginSpec`. Names you can import
only from a submodule, such as `qdash.plugin_sdk.runtime.install_services`, are internal helpers
for QDash and its bundled backends and carry no compatibility promise.

## Documentation

Copy `examples/minimal-backend-plugin/` in the QDash repository for a working starter plugin, and
read the full plugin documentation:

- [Plugins overview and quickstart](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/)
- [Backends, tasks, `WiringIR`, scheduling, and figures](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/backends-and-tasks/)
- [Manifests, `plugins.yaml`, catalogs, metrics, topologies, and knowledge](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/manifest-and-resources/)
- [Hooks, routes, and agent tools](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/extensions/)
- [Testing and conformance (`qdash.plugin_sdk.testing`)](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/testing/)
- [Compatibility, `describe_error`, and scientific data semantics](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/compatibility/)
