"""The static task catalog reads ``TaskRunParams`` classes as ``BaseTask`` merges them.

Each parity test writes a small package, extracts its tasks from source, then imports the
package and compares the published run parameters with the runtime ``run_spec``.
"""

import ast
import importlib
import textwrap
from pathlib import Path
from typing import Any

import pytest

from qdash.api.lib.task_catalog import (
    ConstantCollector,
    extract_tasks_from_source,
    task_constant_collector,
)
from qdash.api.lib.task_catalog.task_run_params import annotation_type
from qdash.api.schemas.task_file import TaskInfo
from qdash.plugin_sdk import BaseTask
from qdash.plugin_sdk.testing import isolated_task_registry

REPO_ROOT = Path(__file__).resolve().parents[5]
QUBEX_SRC = REPO_ROOT / "plugins/qdash-qubex/src"
PACKAGE = "trp_lab"

_TASK_BASE = """
from typing import Any

from qdash.plugin_sdk import BaseTask, RunResult


class LabTask(BaseTask):
    backend = "trp_lab"

    def run(self, backend: Any, qid: str) -> RunResult:
        return RunResult(raw_result=None)

    def postprocess(self, backend: Any, qid: str, run_result: RunResult) -> Any:
        return self.reject("unused")
"""

_SHARED = '''
from typing import Any

from qdash.plugin_sdk import RunParameterSpec, TaskRunParams, Unit, run_param, sweep_param

from trp_lab.base import LabTask

DEFAULT_READOUT = 2 * 512.0
DEFAULT_SHOTS = 1024


def readout_duration_param() -> Any:
    """The shared readout duration."""
    return run_param(DEFAULT_READOUT, unit=Unit.ns, description="Readout duration")


def shots_param() -> Any:
    return run_param(DEFAULT_SHOTS, description="Shots")


def default_shots_param() -> Any:
    return shots_param()


def legacy_readout() -> RunParameterSpec:
    return RunParameterSpec(
        unit=Unit.ns, value_type="float", default=DEFAULT_READOUT, description="Readout"
    )


class SharedParams(TaskRunParams):
    shots: int = default_shots_param()
    readout_duration: float | None = readout_duration_param()


class LeftParams(SharedParams):
    shots: int = run_param(2048)
    left: "list[float]" = run_param([1.0, 2.0], unit="dB")


class RightParams(SharedParams):
    readout_duration: float | None = run_param(None, unit=Unit.ns)
    right: tuple[int, ...] = sweep_param("range", (0, 10, 2))


class SharedTask(LabTask):
    name = ""

    class RunParams(SharedParams):
        delays: tuple[float, ...] = sweep_param("np.linspace", (0, 100, 3), unit=Unit.us)

    run_params = RunParams.bind()
'''

_TASKS = """
from typing import Optional

from qdash.plugin_sdk import (
    RunParameterSpec,
    TaskRunParams,
    Unit,
    int_param,
    run_param,
    sweep_param,
)

from trp_lab import shared
from trp_lab.base import LabTask
from trp_lab.shared import LeftParams, RightParams, SharedTask, legacy_readout

from .shared import SharedParams as Relative

SPAN = 0.25


class Nested(LabTask):
    name = "Nested"

    class RunParams(TaskRunParams):
        shots: int = run_param(1024, unit=Unit.au, description="Shots")
        interval: int = run_param(153600.0, unit="ns", description="Shot interval")
        detuning: float = run_param(default=1e6, unit=Unit.Hz, key="detuning_hz")
        simultaneous: bool = run_param(True)
        mode: "str" = run_param("fast")
        span: float | None = run_param(SPAN * 2, unit=Unit.GHz)
        repetitions: Optional[int] = run_param(None)
        offsets: list[float] = run_param((10.0, 20.0), unit=Unit.dB)
        indices: list[int] | None = run_param([1, 2])
        delays: tuple[float, ...] = sweep_param("np.logspace", (0, 3, 4), unit=Unit.ns)
        steps: tuple[int, ...] | None = sweep_param("np.arange", (0, 10, 5))

    run_params = RunParams.bind()


class CrossModule(LabTask):
    name = "CrossModule"

    class RunParams(shared.SharedParams):
        extra: bool = run_param(False)

    run_params = RunParams.bind()


class Diamond(LabTask):
    name = "Diamond"

    class RunParams(LeftParams, RightParams):
        own: str = run_param("x")

    run_params = RunParams.bind()


class FromRelative(LabTask):
    name = "FromRelative"
    run_params = Relative.bind()


class InheritsBinder(SharedTask):
    name = "InheritsBinder"


class ExtendsBinder(SharedTask):
    name = "ExtendsBinder"

    class RunParams(SharedTask.RunParams):
        shots: int = run_param(4096)
        extra: float = run_param(0.5)

    run_params = RunParams.bind()


class Mixed(LabTask):
    name = "Mixed"
    first = int_param(default=1)
    run_spec = {
        "legacy": RunParameterSpec(value_type="int", default=2),
        "readout": legacy_readout(),
    }

    class RunParams(TaskRunParams):
        shots: int = run_param(3)

    run_params = RunParams.bind()
    last = int_param(default=4)


class InheritsMixed(Mixed):
    name = "InheritsMixed"
"""


def _write(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return path


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _write(tmp_path / PACKAGE / "__init__.py", "")
    _write(tmp_path / PACKAGE / "base.py", _TASK_BASE)
    _write(tmp_path / PACKAGE / "shared.py", _SHARED)
    monkeypatch.syspath_prepend(str(tmp_path))
    return tmp_path


def _extract(root: Path, path: Path) -> dict[str, TaskInfo]:
    extraction = extract_tasks_from_source(
        path.read_text(encoding="utf-8"),
        path.name,
        ConstantCollector(import_roots=(root,)),
        path,
    )
    return {task.name: task for task in extraction.tasks}


def _runtime(module: str) -> dict[str, type[BaseTask]]:
    imported = importlib.import_module(module)
    return {
        cls.name: cls
        for cls in vars(imported).values()
        if isinstance(cls, type) and issubclass(cls, BaseTask) and cls.name
    }


def _assert_parity(static: dict[str, Any], runtime: type[BaseTask]) -> None:
    assert list(static) == list(runtime.run_spec)
    for key, spec in runtime.run_spec.items():
        metadata = static[key]
        assert metadata["value_type"] == spec.value_type, key
        assert metadata["value"] == spec.default, key
        assert metadata.get("unit", "") == spec.unit, key
        assert metadata.get("description", "") == spec.description, key


def test_static_run_parameters_match_the_runtime_run_spec(lab: Path) -> None:
    tasks_path = _write(lab / PACKAGE / "tasks.py", _TASKS)
    static = _extract(lab, tasks_path)
    with isolated_task_registry(PACKAGE):
        runtime = _runtime(f"{PACKAGE}.tasks")

    assert set(static) == set(runtime)
    for name, cls in runtime.items():
        _assert_parity(static[name].run_parameters, cls)


def test_nested_run_params_publish_each_annotated_field(lab: Path) -> None:
    tasks = _extract(lab, _write(lab / PACKAGE / "tasks.py", _TASKS))

    assert tasks["Nested"].run_parameters == {
        "shots": {"unit": "a.u.", "description": "Shots", "value_type": "int", "value": 1024},
        "interval": {
            "unit": "ns",
            "description": "Shot interval",
            "value_type": "int",
            "value": 153600.0,
        },
        "detuning_hz": {"unit": "Hz", "description": "", "value_type": "float", "value": 1e6},
        "simultaneous": {"unit": "", "description": "", "value_type": "bool", "value": True},
        "mode": {"unit": "", "description": "", "value_type": "str", "value": "fast"},
        "span": {"unit": "GHz", "description": "", "value_type": "float", "value": 0.5},
        "repetitions": {"unit": "", "description": "", "value_type": "int", "value": None},
        "offsets": {"unit": "dB", "description": "", "value_type": "list", "value": (10.0, 20.0)},
        "indices": {"unit": "", "description": "", "value_type": "list", "value": (1, 2)},
        "delays": {
            "unit": "ns",
            "description": "",
            "value_type": "np.logspace",
            "value": (0, 3, 4),
        },
        "steps": {"unit": "", "description": "", "value_type": "np.arange", "value": (0, 10, 5)},
    }


def test_cross_module_bases_and_helpers_are_followed(lab: Path) -> None:
    tasks = _extract(lab, _write(lab / PACKAGE / "tasks.py", _TASKS))

    cross = tasks["CrossModule"].run_parameters
    assert list(cross) == ["shots", "readout_duration", "extra"]
    # Two helper calls deep, read with the constants of the helper's module.
    assert cross["shots"] == {
        "unit": "",
        "description": "Shots",
        "value_type": "int",
        "value": 1024,
    }
    assert cross["readout_duration"] == {
        "unit": "ns",
        "description": "Readout duration",
        "value_type": "float",
        "value": 1024.0,
    }
    assert list(tasks["FromRelative"].run_parameters) == ["shots", "readout_duration"]
    # Diamond's MRO is Diamond, Left, Right, Shared.
    diamond = tasks["Diamond"].run_parameters
    assert list(diamond) == ["shots", "readout_duration", "right", "left", "own"]
    assert diamond["shots"]["value"] == 2048
    assert diamond["readout_duration"]["value"] is None
    assert diamond["left"]["value"] == (1.0, 2.0)


def test_task_classes_inherit_binders_across_modules(lab: Path) -> None:
    tasks = _extract(lab, _write(lab / PACKAGE / "tasks.py", _TASKS))

    assert list(tasks["InheritsBinder"].run_parameters) == ["shots", "readout_duration", "delays"]
    extends = tasks["ExtendsBinder"].run_parameters
    assert list(extends) == ["shots", "readout_duration", "delays", "extra"]
    assert extends["shots"]["value"] == 4096


def test_binders_merge_with_run_params_and_run_spec_in_declaration_order(lab: Path) -> None:
    tasks = _extract(lab, _write(lab / PACKAGE / "tasks.py", _TASKS))

    assert list(tasks["Mixed"].run_parameters) == ["first", "legacy", "readout", "shots", "last"]
    assert tasks["Mixed"].run_parameters["readout"] == {
        "unit": "ns",
        "value_type": "float",
        "value": 1024.0,
        "description": "Readout",
    }
    assert list(tasks["InheritsMixed"].run_parameters) == [
        "legacy",
        "readout",
        "first",
        "shots",
        "last",
    ]


def test_unreadable_fields_and_unresolved_binders_are_left_out(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "tasks.py",
        """
        from somewhere import ImportedParams, helper
        from qdash.plugin_sdk import TaskRunParams, run_param, sweep_param


        class Task(BaseTask):
            name = "Task"

            class RunParams(TaskRunParams):
                good: int = run_param(1)
                untyped = run_param(2)
                unsupported: dict[str, int] = run_param({})
                keywords: tuple[float, ...] = sweep_param(value_type="np.linspace", default=(0, 1, 2))
                wrong_points: tuple[float, ...] = sweep_param("range", (0, 4, 1))
                bad_key: int = run_param(1, key=KEY)
                unknown_keyword: int = run_param(1, name="x")
                unresolved: int = helper()
                unread_default: int = run_param(UNKNOWN, unit="ns")

            run_params = RunParams.bind()


        class Unresolved(BaseTask):
            name = "Unresolved"
            run_params = ImportedParams.bind()
        """,
    )
    tasks = _extract(tmp_path, path)

    assert list(tasks["Task"].run_parameters) == ["good", "unread_default"]
    assert tasks["Task"].run_parameters["unread_default"] == {
        "unit": "ns",
        "description": "",
        "value_type": "int",
    }
    assert tasks["Unresolved"].run_parameters == {}


def test_a_run_spec_helper_is_read_from_its_module() -> None:
    source = """
from qdash.plugin_sdk import BaseTask
from qdash_qubex.tasks.base import readout_duration_run_parameter


class Measure(BaseTask):
    name = "Measure"
    run_spec = {"readout_duration": readout_duration_run_parameter()}
"""
    from qdash_qubex.config.constants import DEFAULT_READOUT_DURATION

    [resolved] = extract_tasks_from_source(
        source, "measure.py", task_constant_collector(QUBEX_SRC)
    ).tasks
    [unresolved] = extract_tasks_from_source(
        source, "measure.py", ConstantCollector(import_roots=())
    ).tasks

    assert resolved.run_parameters == {
        "readout_duration": {
            "unit": "ns",
            "value_type": "float",
            "value": DEFAULT_READOUT_DURATION,
            "description": "Readout pulse duration shared by the Qubex calibration session.",
        }
    }
    # Nothing Qubex-specific is assumed when the helper cannot be read.
    assert unresolved.run_parameters == {"readout_duration": {}}


@pytest.mark.parametrize(
    ("annotation", "expected"),
    [
        ("int", ("int", None)),
        ("float | None", ("float", None)),
        ("None | bool", ("bool", None)),
        ("Optional[str]", ("str", None)),
        ("typing.Union[int, None]", ("int", None)),
        ("'list[float]'", ("list", None)),
        ("List[int] | None", ("list", None)),
        ("tuple[float, ...]", (None, "float")),
        ("Optional[tuple[int, ...]]", (None, "int")),
        ("tuple[float, float]", None),
        ("list[str]", None),
        ("int | str", None),
        ("dict[str, int]", None),
        ("'not valid('", None),
    ],
)
def test_annotation_types(annotation: str, expected: tuple[str | None, str | None] | None) -> None:
    declared = annotation_type(ast.parse(annotation, mode="eval").body)

    if expected is None:
        assert declared is None
    else:
        assert declared is not None
        assert (declared.value_type, declared.sweep_points) == expected


SDK_SRC = REPO_ROOT / "sdks/plugin-python/src"

_REEXPORT = """
from qdash.plugin_sdk import TaskRunParams as LabParams
"""

_REGRESSIONS = """
from qdash.plugin_sdk import TaskRunParams as Params, run_param
import qdash.plugin_sdk as sdk

from trp_lab.base import LabTask
from trp_lab.reexport import LabParams

SHOTS = 512
shots = 9


def shots_param(shots=1024):
    return run_param(shots, description="Shots")


def keyword_param(*, count=SHOTS * 2):
    return run_param(count)


def nested_param(shots_param=None):
    return run_param(3)


class Aliased(LabTask):
    name = "Aliased"

    class RunParams(Params):
        shots: int = run_param(1)

    run_params = RunParams.bind()


class ModuleAttribute(LabTask):
    name = "ModuleAttribute"

    class RunParams(sdk.TaskRunParams):
        shots: int = run_param(2)

    run_params = RunParams.bind()


class Reexported(LabTask):
    name = "Reexported"

    class RunParams(LabParams):
        shots: int = run_param(3)

    run_params = RunParams.bind()


class Parent(LabTask):
    name = ""

    class RunParams(Params):
        shots: int = run_param(1024)

    run_params = RunParams.bind()


class Middle(Parent):
    name = ""


class Child(Middle):
    name = "Child"

    class RunParams(Middle.RunParams):
        count: int = run_param(2)

    run_params = RunParams.bind()


class HelperDefaults(LabTask):
    name = "HelperDefaults"

    class RunParams(Params):
        shots: int = shots_param()
        count: int = keyword_param()
        nested: int = nested_param()

    run_params = RunParams.bind()
"""


@pytest.fixture
def regressions(lab: Path) -> Path:
    _write(lab / PACKAGE / "reexport.py", _REEXPORT)
    return _write(lab / PACKAGE / "regressions.py", _REGRESSIONS)


@pytest.mark.parametrize("sdk_on_roots", [False, True])
def test_aliases_inherited_nested_classes_and_helper_defaults_match_the_runtime(
    lab: Path, regressions: Path, sdk_on_roots: bool
) -> None:
    roots = (lab, SDK_SRC) if sdk_on_roots else (lab,)
    extraction = extract_tasks_from_source(
        regressions.read_text(encoding="utf-8"),
        regressions.name,
        ConstantCollector(import_roots=roots),
        regressions,
    )
    static = {task.name: task.run_parameters for task in extraction.tasks}
    with isolated_task_registry(PACKAGE):
        runtime = _runtime(f"{PACKAGE}.regressions")

    assert set(static) == set(runtime)
    for name, cls in runtime.items():
        _assert_parity(static[name], cls)
    assert {key: value["value"] for key, value in static["Aliased"].items()} == {"shots": 1}
    assert {key: value["value"] for key, value in static["Child"].items()} == {
        "shots": 1024,
        "count": 2,
    }
    # The parameter, not the module variable ``shots = 9``, gives the default.
    assert {key: value["value"] for key, value in static["HelperDefaults"].items()} == {
        "shots": 1024,
        "count": 1024,
        "nested": 3,
    }


def test_a_local_class_named_task_run_params_is_not_the_sdk_root(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "tasks.py",
        """
        from qdash.plugin_sdk import BaseTask, run_param


        class TaskRunParams:
            pass


        class Task(BaseTask):
            name = "Task"

            class RunParams(TaskRunParams):
                shots: int = run_param(1)

            run_params = RunParams.bind()
        """,
    )

    assert _extract(tmp_path, path)["Task"].run_parameters == {}


def test_a_helper_whose_default_cannot_be_read_is_not_followed(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "tasks.py",
        """
        from qdash.plugin_sdk import BaseTask, TaskRunParams, run_param

        shots = 9


        def shots_param(shots=unknown()):
            return run_param(shots)


        def variadic(*shots):
            return run_param(shots)


        class Task(BaseTask):
            name = "Task"

            class RunParams(TaskRunParams):
                unreadable: int = shots_param()
                star: int = variadic()
                kept: int = run_param(1)

            run_params = RunParams.bind()
        """,
    )

    assert list(_extract(tmp_path, path)["Task"].run_parameters) == ["kept"]
