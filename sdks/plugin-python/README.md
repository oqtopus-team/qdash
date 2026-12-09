# qdash-plugin-sdk

`qdash-plugin-sdk` holds the contracts a QDash backend or calibration task plugin is written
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

## Implement a backend

Subclass `BaseBackend` and implement the connection methods. QDash creates the backend with its
session config, a mapping with the keys of `BackendSessionConfig`; `config["backend_options"]`
already merges the backend's `options` from `config/app/backend.yaml` with the run's own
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
backend reads or writes another unit. `PostProcessResult.figures` accepts any figure object;
QDash saves Plotly figures.

## Register the plugin

Register the task modules under the `qdash.calibtasks` entry point group, named after the
backend, so the QDash worker loads them once the package is installed:

```toml
[project.entry-points."qdash.calibtasks"]
my_backend = "my_lab.tasks"
```

Then enable the backend in QDash's `config/app/backend.yaml`, for both the API and the worker:

```yaml
backends:
  my_backend:
    description: "Lab backend"
    adapter: "my_lab.backend:MyBackend"
    options:
      shots_cap: 1024
    tasks:
      One Qubit:
        - CheckT1
```
