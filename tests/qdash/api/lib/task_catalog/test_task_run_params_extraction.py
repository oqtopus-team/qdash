"""The static task catalog reads ``TaskRunParams`` classes as ``BaseTask`` merges them.

Each parity test writes a small package, extracts its tasks from source, then imports the
package and compares the published run parameters with the runtime ``run_spec``.
"""

import ast
import importlib
import json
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


class FirstParams(TaskRunParams):
    first: int = run_param(1)


class LastParams(TaskRunParams):
    last: int = run_param(4)


class Mixed(LabTask):
    name = "Mixed"
    first_params = FirstParams.bind()
    run_spec = {
        "legacy": RunParameterSpec(value_type="int", default=2),
        "readout": legacy_readout(),
    }

    class RunParams(TaskRunParams):
        shots: int = run_param(3)

    run_params = RunParams.bind()
    last_params = LastParams.bind()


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


def test_an_unresolved_run_spec_helper_publishes_its_keywords_only(lab: Path) -> None:
    path = _write(lab / PACKAGE / "tasks.py", _TASKS)
    extraction = extract_tasks_from_source(
        path.read_text(encoding="utf-8"), path.name, ConstantCollector(import_roots=()), path
    )
    [mixed] = [task for task in extraction.tasks if task.name == "Mixed"]

    # Nothing is assumed about the helper when its module cannot be read.
    assert mixed.run_parameters["readout"] == {}


_HIERARCHY = """
from qdash.plugin_sdk import RunParameterSpec, TaskRunParams, run_param

from trp_lab.base import LabTask


class BaseParams(TaskRunParams):
    shots: int = run_param(10)
    detuning: float = run_param(1.0, key="detuning_hz")


class Base(LabTask):
    name = ""
    run_spec = {"legacy": RunParameterSpec(value_type="int", default=1)}
    run_params = BaseParams.bind()


class Child(Base):
    name = "Child"

    class RunParams(BaseParams):
        shots: int = run_param(20)
        extra: bool = run_param(False)

    run_params = RunParams.bind()


class Renamed(Base):
    name = "Renamed"

    class RunParams(TaskRunParams):
        shots: int = run_param(10)
        detuning: float = run_param(2.0, key="detuning_ghz")

    run_params = RunParams.bind()


class OwnDict(Base):
    name = "OwnDict"
    run_spec = {"own": RunParameterSpec(value_type="int", default=3)}


class LegacyBase(LabTask):
    run_spec = {"legacy": RunParameterSpec(value_type="int", default=1)}


class LegacyChild(LegacyBase):
    name = "LegacyChild"


class RootParams(TaskRunParams):
    shots: int = run_param(1)


class RightParams(TaskRunParams):
    shots: int = run_param(2)


class Root(LabTask):
    name = ""
    run_params = RootParams.bind()
    run_spec = {"legacy": RunParameterSpec(value_type="int", default=0)}


class Left(Root):
    name = ""


class Right(Root):
    name = ""
    run_params = RightParams.bind()


class Diamond(Left, Right):
    name = "Diamond"


class Swapped(Right, Left):
    name = "Swapped"

    class ExtraParams(TaskRunParams):
        extra: int = run_param(3)

    extra_params = ExtraParams.bind()


class Reassigned(LabTask):
    name = "Reassigned"
    run_params = RootParams.bind()
    run_params = None

    class CountParams(TaskRunParams):
        count: int = run_param(2)

    count_params = CountParams.bind()
"""


def test_task_classes_merge_inherited_binders_in_c3_order(lab: Path) -> None:
    path = _write(lab / PACKAGE / "hierarchy.py", _HIERARCHY)
    tasks = {name: task.run_parameters for name, task in _extract(lab, path).items()}
    with isolated_task_registry(PACKAGE):
        runtime = _runtime(f"{PACKAGE}.hierarchy")

    assert set(tasks) == set(runtime)
    for name, cls in runtime.items():
        if name != "LegacyChild":
            _assert_parity(tasks[name], cls)
    assert list(tasks["Child"]) == ["legacy", "shots", "detuning_hz", "extra"]
    assert tasks["Child"]["shots"]["value"] == 20
    assert list(tasks["Renamed"]) == ["legacy", "shots", "detuning_ghz"]
    assert list(tasks["OwnDict"]) == ["shots", "detuning_hz", "own"]
    # Without any binder a class publishes its own run_spec only, not the inherited one.
    assert tasks["LegacyChild"] == {}
    assert list(runtime["LegacyChild"].run_spec) == ["legacy"]
    # Diamond's MRO is Diamond, Left, Right, Root: Right's binder is more specific.
    assert list(tasks["Diamond"]) == ["legacy", "shots"]
    assert tasks["Diamond"]["shots"]["value"] == 2
    assert list(tasks["Swapped"]) == ["legacy", "shots", "extra"]
    assert list(tasks["Reassigned"]) == ["count"]


def test_unresolved_and_inconsistent_bases_are_not_followed(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "tasks.py",
        """
        from qdash.plugin_sdk import BaseTask, RunParameterSpec, TaskRunParams, run_param


        class OwnParams(TaskRunParams):
            own: int = run_param(4)


        class Root(BaseTask):
            name = ""
            run_spec = {"legacy": RunParameterSpec(value_type="int", default=0)}


        class Left(Root):
            name = ""


        class ImportedBase(SomeTask):
            name = "ImportedBase"
            run_params = OwnParams.bind()


        class Inconsistent(Root, Left):
            name = "Inconsistent"
            run_params = OwnParams.bind()
        """,
    )
    tasks = _extract(tmp_path, path)

    assert list(tasks["ImportedBase"].run_parameters) == ["own"]
    # Python cannot linearize (Root, Left), so no base is followed.
    assert list(tasks["Inconsistent"].run_parameters) == ["own"]


def test_check_control_amplitude_publishes_its_runtime_run_spec() -> None:
    from qdash_qubex.tasks.cw.check_control_amplitude import CheckControlAmplitude

    source = QUBEX_SRC / "qdash_qubex/tasks/cw/check_control_amplitude.py"
    [task] = extract_tasks_from_source(
        source.read_text(encoding="utf-8"),
        "cw/check_control_amplitude.py",
        task_constant_collector(QUBEX_SRC),
        source,
    ).tasks
    catalog = json.loads((QUBEX_SRC / "qdash_qubex/task_catalog.json").read_text(encoding="utf-8"))
    [published] = [
        entry for entry in catalog["backends"]["qubex"] if entry["name"] == "CheckControlAmplitude"
    ]

    assert json.loads(json.dumps(task.run_parameters)) == published["run_parameters"]
    _assert_parity(task.run_parameters, CheckControlAmplitude)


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
