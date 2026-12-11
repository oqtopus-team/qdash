# qdash-plugin-sdk

`qdash-plugin-sdk` is how QDash supports Bring Your Own Control (BYOC): a lab connects its own
control stack to QDash as a plugin package built on this SDK, with no change to QDash itself.
See [Plugins](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/) for the
guide.

The SDK holds the contracts a QDash backend or calibration task plugin is written
against: `BaseBackend`, `BaseTask`, the parameter specs and models, the result types, and the
canonical `Unit` labels. It installs as the `qdash.plugin_sdk` package and depends only on
Pydantic and `typing-extensions`, so a plugin can be developed and unit tested without the QDash
server, Prefect, MongoDB, or Qubex. The QDash worker imports the same classes, so a task a plugin
defines registers in the worker's task registry.

## Install

Add the package to the plugin's dependencies:

```toml
[project]
dependencies = ["qdash-plugin-sdk"]
```

Import everything from `qdash.plugin_sdk`. A plugin must not import `qdash.common`,
`qdash.datamodel`, `qdash.workflow`, or other server modules, which are not part of this
contract. NumPy is optional: `RunParameterModel.get_value()` imports it only for the
`np.linspace`, `np.logspace`, and `np.arange` value types.

## Trust and contract stability

The `qdash.plugin_sdk` package is a dependency and contract boundary, not a security boundary. A
plugin runs in-process in the QDash API and worker, with full access to Python, the environment
variables that hold QDash's secrets, the filesystem, and QDash's database and Prefect
credentials. Install only plugins you trust. QDash logs plugin errors with `describe_error`,
which withholds the message of a general exception to prevent accidental leaks of configured
secrets; QDash's own `PluginError`, `PluginCompatibilityError`, and `PluginsConfigError` keep
their messages, and a `ModuleNotFoundError` keeps the missing module's name. This is not
sandboxing.

`PLUGIN_SDK_API_VERSION` follows Semantic Versioning, and the public contract is
`qdash.plugin_sdk.__all__`. Changes in `1.x` are additive. A name or behavior to be removed
emits a `DeprecationWarning` for at least one minor release first and is removed only in `2.0`.
See [Plugins](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/#trust-and-security-model)
for details.

## Implement a backend

Subclass `BaseBackend` and implement the connection methods. QDash creates the backend with its
session config, a mapping with the keys of `BackendSessionConfig`; `config["backend_options"]`
already merges the backend's `options` from `config/app/plugins.yaml` with the run's own
`backend_options`.

```python
from collections.abc import Mapping
from typing import Any

from qdash.plugin_sdk import BaseBackend


class MyBackend(BaseBackend):
    name = "my_backend"

    def __init__(self, config: Mapping[str, Any]) -> None:
        self.options = dict(config.get("backend_options") or {})
        self._session: object | None = None

    def connect(self) -> None:
        self._session = self._session or open_session(self.options)

    def disconnect(self) -> None:
        self._session = None

    @property
    def is_connected(self) -> bool:
        return self._session is not None

    def version(self) -> str:
        return "my_backend 1.0"

    def get_instance(self) -> object:
        self.connect()
        return self._session
```

During an execution, `get_qubit_calibration_data(qid)` and `get_coupling_calibration_data(qid)`
return the stored calibration parameters of the execution's chip, keyed by parameter name, with
each value a mapping holding at least `value` and `unit`. QDash binds the database reader before
the execution starts; outside one, both methods return an empty mapping. Tests bind their own
reader with `bind_calibration_data_provider()`.

## Describe wiring and scheduling

A backend describes which hardware each qubit and MUX uses with a `WiringIR`: sets of resource
IDs per qubit (`qubit_resources`) and per MUX (`mux_resources`), plus optional tags. Two qubits
conflict when their resources overlap. Override `BaseBackend.load_wiring_ir(chip_id)` to convert
the backend's native wiring into one.

Scheduler plugins implement `OneQubitSchedulerPlugin` or `TwoQubitSchedulerPlugin`: a `name` and
a `plan(request)` method that turns a `OneQubitScheduleInput` or `TwoQubitScheduleInput` into a
`SchedulePlan` of rounds. `ResourceConflictOneQubitScheduler` and
`ResourceConflictTwoQubitScheduler` are the generic plugins QDash uses by default; they keep
qubits on the same MUX, couplings on the same qubit, and targets with overlapping `WiringIR`
resources in different rounds.

```python
from qdash.plugin_sdk import OneQubitScheduleInput, ResourceConflictOneQubitScheduler, WiringIR

# Qubits 0 and 1 share readout line 0; qubit 2 has its own line.
wiring = WiringIR(
    qubit_resources={"0": {"readout:line0"}, "1": {"readout:line0"}, "2": {"readout:line1"}}
)
plan = ResourceConflictOneQubitScheduler().plan(
    OneQubitScheduleInput(chip_id="chip", qids=("0", "1", "2"), wiring=wiring)
)
assert plan.rounds == (("0", "2"), ("1",))
```

A backend picks its own plugins with `default_one_qubit_scheduler_plugin()` and
`default_two_qubit_scheduler_plugin()`. A package can also provide a plugin with a
`SchedulerSpec` in its `PluginSpec` (see [Register the plugin](#register-the-plugin)),
whose `target` names a plugin instance or a class that builds one without arguments:

```python
SchedulerSpec(name="my-lab-1q", target="my_lab.scheduling:MyLabScheduler")
```

## Implement a task

Declare shared parameter definitions once with `ParameterDef`, then build each task's
`input_spec` and `output_spec` with `inputs(...)` and `outputs(...)`. Run parameters use
`RunParameterSpec`. The QDash task catalog reads these declarations from the source without
importing it, so keep them literal: module-level `name = ParameterDef(...)` calls with literal
arguments and `unit=Unit.<MEMBER>`, and class-level `inputs(...)`, `outputs(...)`, and
`TaskDocumentation(...)` calls.

```python
# my_lab/params.py
from qdash.plugin_sdk import ParameterDef, Unit

qubit_frequency = ParameterDef(
    name="qubit_frequency", unit=Unit.GHz, description="Qubit bare frequency"
)
t1 = ParameterDef(name="t1", unit=Unit.us, description="T1 time")
```

```python
# my_lab/tasks/check_t1.py
from typing import ClassVar

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    PostProcessResult,
    PreProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
)
from my_lab import params


class CheckT1(BaseTask):
    name = "CheckT1"
    backend = "my_backend"
    task_type = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description="Measure the energy relaxation time T1."
    )
    input_spec = inputs(params.qubit_frequency)
    output_spec = outputs(params.t1)
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "shots": RunParameterSpec(unit=Unit.none, value_type="int", default=1024),
    }

    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        ...

    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        ...

    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        ...

    def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
        raise NotImplementedError
```

Store values in the canonical unit of each parameter. `convert_unit(value, from_unit, to_unit)`
converts between frequency units (`Hz` to `GHz`) and between time units (`ns` to `s`) when a
backend reads or writes another unit. `PostProcessResult.figures` takes a list of figures, and
QDash saves each by its type, so a task can save figures without Plotly or an image renderer:

- a `FigureArtifact`, which carries PNG bytes, a Plotly JSON mapping, or both;
- a Plotly `Figure` or `FigureWidget`, saved as JSON and, when an image renderer is installed,
  as PNG;
- a Plotly figure as a plain mapping (`{"data": [...], "layout": {...}}`);
- PNG `bytes`;
- a Matplotlib figure, or any object with a `savefig` method, saved as PNG.

## Register the plugin

Declare everything the plugin adds in one `PluginSpec`, in a module that imports only
`qdash.plugin_sdk`, and publish it through a `qdash.plugins` entry point named after its `id`, so
QDash finds the backend and the worker loads its task modules once the package is installed:

```python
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
[project.entry-points."qdash.plugins"]
my-lab = "my_lab.plugin:PLUGIN"
```

To add tasks to a backend another plugin provides, such as `qubex`, use
`TaskSpec(backend="qubex", modules=("my_lab.qubex_tasks",))` in `tasks` instead.

Installing the package is enough: the backend and all its tasks become available in the API and
the worker with no `config/app/plugins.yaml` entry. Add an entry only to set deployment options,
run the backend on its own `work_pool`, list and group its tasks, or hide some with
`disabled_tasks`:

```yaml
backends:
  my_backend:
    description: "Lab backend"
    options:
      shots_cap: 1024
    work_pool: "my-lab-pool"
    tasks:
      One Qubit:
        - CheckT1
```

## Check conformance

`qdash.plugin_sdk.testing` checks a plugin against the contracts QDash relies on, with no test
framework required: each helper raises an `AssertionError` that names the broken contract.
`run_plugin_conformance` checks the `PluginSpec`, imports the entry point module in a fresh
interpreter to confirm it loads no QDash server module or heavy library, and checks each backend
manifest, including its topology templates. It resolves each knowledge set and declared task
catalog as QDash reads them, drives each backend through `connect()` and `disconnect()`, and runs
every task the backend's task modules define, hand-written or built by `calibration_task` or
`make_task`. A declared task catalog must list exactly those tasks:

```python
from qdash.plugin_sdk.testing import isolated_task_registry, run_plugin_conformance

from my_lab.backend import MyBackend
from my_lab.plugin import PLUGIN


def test_plugin_conforms() -> None:
    with isolated_task_registry("my_lab"):
        run_plugin_conformance(
            PLUGIN,
            entry_point="my_lab.plugin:PLUGIN",
            backend_factories={"my_backend": lambda: MyBackend({})},
            extra_forbidden_prefixes=("my_control_sdk",),
        )
```

`examples/minimal-backend-plugin/` in the QDash repository is a complete plugin that passes these
checks; copy it to start a new one.
