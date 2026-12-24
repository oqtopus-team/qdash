"""The static task catalog reads RunParam attributes like the run_spec entries they replace."""

import ast
import json
from pathlib import Path

import pytest

from qdash.api.lib.task_catalog import (
    ConstantCollector,
    extract_tasks_from_source,
    task_constant_collector,
)
from qdash.api.lib.task_catalog.parameters import extract_run_param
from qdash.api.schemas.task_file import TaskInfo
from qdash_qubex.tasks.cw.check_control_amplitude import CheckControlAmplitude

REPO_ROOT = Path(__file__).resolve().parents[5]
QUBEX_SRC = REPO_ROOT / "plugins/qdash-qubex/src"
LABONEQ_SRC = REPO_ROOT / "plugins/qdash-laboneq/src"
CONTROL_AMPLITUDE = QUBEX_SRC / "qdash_qubex/tasks/cw/check_control_amplitude.py"
RAMSEY = LABONEQ_SRC / "qdash_laboneq/tasks/one_qubit_coarse/check_ramsey.py"

_HEADER = """
from qdash.plugin_sdk import BaseTask, RunParameterSpec, Unit
from qdash.plugin_sdk import bool_param, float_list_param, float_param, int_param
from qdash.plugin_sdk import optional_float_param, str_param, sweep_param
import qdash.plugin_sdk as sdk

SHOTS = 2 * 512
"""


def _tasks(source: str, *roots: Path) -> dict[str, TaskInfo]:
    extraction = extract_tasks_from_source(
        _HEADER + source, "tasks.py", ConstantCollector(import_roots=roots)
    )
    return {task.name: task for task in extraction.tasks}


def _run_parameters(source: str, *roots: Path) -> dict[str, dict[str, object]]:
    [task] = _tasks(source, *roots).values()
    return task.run_parameters


def test_run_params_publish_what_the_equivalent_run_spec_publishes() -> None:
    declared = _run_parameters("""
class Declared(BaseTask):
    name = "Declared"
    run_spec = {
        "shots": RunParameterSpec(
            unit=Unit.au, value_type="int", default=SHOTS, description="Shots"
        ),
        "detuning": RunParameterSpec(
            unit=Unit.MHz, value_type="float", default=1.5, description="Detuning"
        ),
        "simultaneous": RunParameterSpec(
            unit=Unit.none, value_type="bool", default=True, description=""
        ),
        "mode": RunParameterSpec(unit=Unit.none, value_type="str", default="fast", description=""),
        "span": RunParameterSpec(unit=Unit.GHz, value_type="float", default=None, description=""),
        "delays": RunParameterSpec(
            unit=Unit.ns, value_type="np.logspace", default=(0, 3, 4), description="Delays"
        ),
        "steps": RunParameterSpec(
            unit=Unit.none, value_type="np.arange", default=(0, 10, 2), description=""
        ),
        "offsets": RunParameterSpec(
            unit=Unit.dB, value_type="list", default=(10.0, 20.0), description=""
        ),
    }
""")
    descriptors = _run_parameters("""
class Descriptors(BaseTask):
    name = "Descriptors"
    shots = int_param(default=SHOTS, unit=Unit.au, description="Shots")
    detuning_mhz = float_param(default=1.5, unit="MHz", description="Detuning", name="detuning")
    simultaneous = bool_param(default=True)
    mode = str_param(default="fast")
    span = optional_float_param(unit=Unit.GHz)
    delays = sdk.sweep_param(
        default=(0, 3, 4), value_type="np.logspace", unit=Unit.ns, description="Delays"
    )
    steps = sweep_param(value_type="np.arange", default=(0, 10, 2), dtype=int)
    offsets = float_list_param(default=[10.0, 20.0], unit=Unit.dB)
""")

    assert descriptors == declared
    assert list(descriptors) == list(declared)
    assert descriptors["shots"]["value"] == 1024


def test_a_default_that_cannot_be_read_statically_is_omitted() -> None:
    parameters = _run_parameters("""
class Unreadable(BaseTask):
    name = "Unreadable"
    shots = int_param(default=compute_shots(), description="Shots")
    blank = float_list_param(default=None)
    empty = float_list_param()
""")

    assert "value" not in parameters["shots"]
    assert parameters["blank"]["value"] is None
    assert parameters["empty"]["value"] == ()


def test_run_params_merge_with_run_spec_in_declaration_order() -> None:
    parameters = _run_parameters("""
class Mixed(BaseTask):
    name = "Mixed"
    first = int_param(default=1)
    run_spec = {"legacy": RunParameterSpec(value_type="int", default=2)}
    last = int_param(default=3)
""")

    assert list(parameters) == ["first", "legacy", "last"]
    assert parameters["legacy"] == {"value_type": "int", "value": 2}


def test_run_params_inherit_from_classes_of_the_same_module() -> None:
    tasks = _tasks("""
class Base(BaseTask):
    name = ""
    run_spec = {"legacy": RunParameterSpec(value_type="int", default=1)}
    shots = int_param(default=10)
    detuning = float_param(default=1.0, name="detuning_hz")

class Child(Base):
    name = "Child"
    shots = int_param(default=20)
    extra = bool_param(default=False)

class Renamed(Base):
    name = "Renamed"
    detuning = float_param(default=2.0, name="detuning_ghz")

class OwnDict(Base):
    name = "OwnDict"
    run_spec = {"own": RunParameterSpec(value_type="int", default=3)}

class LegacyBase(BaseTask):
    run_spec = {"legacy": RunParameterSpec(value_type="int", default=1)}

class LegacyChild(LegacyBase):
    name = "LegacyChild"

class ImportedBase(SomeTask):
    name = "ImportedBase"
    shots = int_param(default=5)
""")

    child = tasks["Child"].run_parameters
    assert list(child) == ["legacy", "shots", "detuning_hz", "extra"]
    assert child["shots"]["value"] == 20
    assert list(tasks["Renamed"].run_parameters) == ["legacy", "shots", "detuning_ghz"]
    assert list(tasks["OwnDict"].run_parameters) == ["shots", "detuning_hz", "own"]
    # Without any RunParam a class publishes its own run_spec only, as before.
    assert tasks["LegacyChild"].run_parameters == {}
    assert list(tasks["ImportedBase"].run_parameters) == ["shots"]


def test_run_params_follow_the_c3_method_resolution_order() -> None:
    tasks = _tasks("""
class Root(BaseTask):
    name = ""
    shots = int_param(default=1)
    run_spec = {"legacy": RunParameterSpec(value_type="int", default=0)}

class Left(Root):
    name = ""

class Right(Root):
    name = ""
    shots = int_param(default=2)

class Child(Left, Right):
    name = "Child"

class Swapped(Right, Left):
    name = "Swapped"
    extra = int_param(default=3)

class Inconsistent(Root, Left):
    name = "Inconsistent"
    own = int_param(default=4)
""")

    # Child's MRO is Child, Left, Right, Root: Right's override is more specific than Root's.
    assert tasks["Child"].run_parameters == {
        "shots": {"unit": "", "description": "", "value_type": "int", "value": 2},
        "legacy": {"value_type": "int", "value": 0},
    }
    assert list(tasks["Child"].run_parameters) == ["legacy", "shots"]
    assert list(tasks["Swapped"].run_parameters) == ["legacy", "shots", "extra"]
    assert tasks["Swapped"].run_parameters["shots"]["value"] == 2
    # Python cannot linearize (Root, Left), so no base is followed.
    assert list(tasks["Inconsistent"].run_parameters) == ["own"]


def test_a_reassigned_attribute_is_no_longer_a_run_param() -> None:
    parameters = _run_parameters("""
class Reassigned(BaseTask):
    name = "Reassigned"
    shots = int_param(default=1)
    shots = None
    count = int_param(default=2)
""")

    assert list(parameters) == ["count"]


@pytest.mark.parametrize(
    "source",
    [
        "int_param(1)",
        "unknown_param(default=1)",
        "int_param(default=1, name=NAME)",
        "RunParameterSpec(default=1)",
        "SHOTS",
        "sweep_param(default=(0, 3, 1))",
        "sweep_param(value_type='range', default=(0, 3, 1))",
        "sweep_param(value_type=VALUE_TYPE, default=(0, 3, 1))",
        "sweep_param(value_type=['np.linspace'], default=(0, 3, 1))",
        "sweep_param(value_type={'np.linspace': 1}, default=(0, 3, 1))",
        "sweep_param(value_type=1, default=(0, 3, 1))",
    ],
)
def test_only_keyword_factory_calls_with_literal_names_are_run_params(source: str) -> None:
    assert extract_run_param(ast.parse(source, mode="eval").body) is None


def test_check_control_amplitude_publishes_its_former_run_spec() -> None:
    """The RunParam migration keeps the catalog and the run_spec of CheckControlAmplitude."""
    extraction = extract_tasks_from_source(
        CONTROL_AMPLITUDE.read_text(encoding="utf-8"),
        "cw/check_control_amplitude.py",
        task_constant_collector(QUBEX_SRC),
        CONTROL_AMPLITUDE,
    )
    [task] = extraction.tasks
    catalog = json.loads((QUBEX_SRC / "qdash_qubex/task_catalog.json").read_text(encoding="utf-8"))
    [published] = [
        entry for entry in catalog["backends"]["qubex"] if entry["name"] == "CheckControlAmplitude"
    ]

    assert json.loads(json.dumps(task.run_parameters)) == published["run_parameters"]
    assert list(task.run_parameters) == list(CheckControlAmplitude.run_spec)
    for key, spec in CheckControlAmplitude.run_spec.items():
        assert task.run_parameters[key] == {
            "unit": spec.unit,
            "value_type": spec.value_type,
            "value": spec.default,
            "description": spec.description,
        }


def test_check_ramsey_publishes_its_former_run_spec() -> None:
    extraction = extract_tasks_from_source(
        RAMSEY.read_text(encoding="utf-8"),
        "one_qubit_coarse/check_ramsey.py",
        ConstantCollector(import_roots=(LABONEQ_SRC,)),
        RAMSEY,
    )
    [task] = extraction.tasks

    assert task.run_parameters == {
        "delay_range": {
            "unit": "ns",
            "value_type": "np.linspace",
            "value": (0, 20_000, 101),
            "description": "Delay between the pi/2 pulses as [start, stop, num]",
        },
        "detuning": {
            "unit": "Hz",
            "value_type": "float",
            "value": 1_000_000.0,
            "description": "Virtual detuning added through the phase of the second pi/2 pulse",
        },
        "count": {
            "unit": "",
            "value_type": "int",
            "value": 1024,
            "description": "Averages per delay",
        },
    }


@pytest.mark.parametrize("dtype", ["", ", dtype=float", ", dtype=int"])
def test_sweep_param_publishes_its_value_type_and_not_its_dtype(dtype: str) -> None:
    node = ast.parse(
        f"sweep_param(value_type='np.linspace', default=(0, 4, 3), unit=Unit.ns{dtype})",
        mode="eval",
    ).body

    assert extract_run_param(node) == (
        None,
        {"unit": "ns", "description": "", "value_type": "np.linspace", "value": (0, 4, 3)},
    )
