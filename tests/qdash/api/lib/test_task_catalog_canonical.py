"""The static task catalog resolves the plugin SDK's canonical parameter definitions."""

import ast
from pathlib import Path

from qdash.api.lib.task_catalog import ConstantCollector, extract_tasks_from_source
from qdash.api.lib.task_catalog.registry import (
    MODULE_DEFINITIONS,
    canonical_definitions,
    collect_parameter_namespaces,
    read_parameter_definitions,
)
from qdash.plugin_sdk import CANONICAL_PARAMETERS

# Imports would fail if executed: the catalog must read the canonical names without them.
REGISTRY_SOURCE = """
raise RuntimeError("imported")

from qdash.plugin_sdk import ParameterDef, Unit
from qdash.plugin_sdk.canonical_params import qubit_frequency, t1 as relaxation_time
from qdash.plugin_sdk.canonical_params import CANONICAL_PARAMETERS, not_canonical
from other.canonical_params import t2_echo

local = ParameterDef(name="local", unit=Unit.ns, description="Local")
"""


def _write(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def test_canonical_definitions_match_the_sdk() -> None:
    definitions = canonical_definitions()

    assert set(definitions) == set(CANONICAL_PARAMETERS)
    for name, parameter in CANONICAL_PARAMETERS.items():
        assert definitions[name] == {
            "name": parameter.name,
            "unit": str(parameter.unit),
            "description": parameter.description,
        }
    assert definitions["t1"]["unit"] == "μs"


def test_registry_reexports_of_canonical_definitions_are_read_statically() -> None:
    definitions = read_parameter_definitions(ast.parse(REGISTRY_SOURCE))

    assert definitions == {
        "qubit_frequency": {
            "name": "qubit_frequency",
            "unit": "GHz",
            "description": "Qubit bare frequency",
        },
        "relaxation_time": {"name": "t1", "unit": "μs", "description": "T1 time"},
        "local": {"name": "local", "unit": "ns", "description": "Local"},
    }


def test_task_references_resolve_through_a_registry_that_reexports_canonical_ones(
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    _write(root / "lab/__init__.py", "raise RuntimeError('imported')\n")
    _write(root / "lab/params.py", REGISTRY_SOURCE)
    task = _write(
        tmp_path / "tasks/lab/task.py",
        "from lab import params as lp\n\n"
        "class CanonicalTask:\n"
        '    name = "CanonicalTask"\n'
        "    input_spec = inputs(lp.qubit_frequency, decay=lp.relaxation_time.optional())\n"
        "    output_spec = outputs(lp.relaxation_time, lp.local)\n",
    )

    result = extract_tasks_from_source(
        task.read_text(), "task.py", ConstantCollector(import_roots=(root,)), origin=task
    )

    [info] = result.tasks
    assert info.input_parameters == {
        "qubit_frequency": {
            "resolution": "database_required",
            "user_override": "allowed",
            "default_value": None,
            "unit": "GHz",
            "description": "Qubit bare frequency",
        },
        "decay": {
            "resolution": "database_optional",
            "user_override": "allowed",
            "default_value": None,
            "unit": "μs",
            "description": "T1 time",
            "parameter_name": "t1",
        },
    }
    assert info.output_parameters == ["t1", "local"]


def test_task_modules_may_import_the_canonical_module_directly(tmp_path: Path) -> None:
    # No import root holds the SDK, as for a plugin built outside the QDash repository.
    task = _write(
        tmp_path / "tasks/lab/task.py",
        "from qdash.plugin_sdk import canonical_params as cp\n"
        "from qdash.plugin_sdk import canonical_params\n\n"
        "class CanonicalTask:\n"
        '    name = "CanonicalTask"\n'
        "    input_spec = inputs(cp.readout_frequency)\n"
        "    output_spec = outputs(canonical_params.t2_echo, cp.ramsey_frequency)\n",
    )
    module = ast.parse(task.read_text())

    namespaces = collect_parameter_namespaces(module, task, ConstantCollector(()))
    result = extract_tasks_from_source(
        task.read_text(), "task.py", ConstantCollector(()), origin=task
    )

    assert set(namespaces) == {"cp", "canonical_params"}
    assert namespaces["cp"] == canonical_definitions()
    [info] = result.tasks
    assert info.input_parameters["readout_frequency"]["unit"] == "GHz"
    assert info.output_parameters == ["t2_echo", "ramsey_frequency"]


def test_relative_canonical_imports_are_not_the_sdk_module() -> None:
    module = ast.parse(
        "from .qdash.plugin_sdk import canonical_params\nfrom .canonical_params import t1\n"
    )

    assert read_parameter_definitions(module) == {}
    assert collect_parameter_namespaces(module, None, ConstantCollector(())) == {}


def test_task_modules_may_reference_canonical_definitions_they_import_by_name(
    tmp_path: Path,
) -> None:
    task = _write(
        tmp_path / "tasks/lab/task.py",
        "from qdash.plugin_sdk.canonical_params import t1 as decay, qubit_frequency\n\n"
        "class DecayTask:\n"
        '    name = "DecayTask"\n'
        "    input_spec = inputs(\n"
        "        decay,\n"
        "        target_frequency=qubit_frequency.role('target').optional(),\n"
        "        shots=InputParameterSpec.default_only(default=1024),\n"
        "    )\n"
        "    output_spec = outputs(decay)\n",
    )

    result = extract_tasks_from_source(
        task.read_text(), "task.py", ConstantCollector(()), origin=task
    )

    [info] = result.tasks
    assert info.input_parameters == {
        "t1": {
            "resolution": "database_required",
            "user_override": "allowed",
            "default_value": None,
            "unit": "μs",
            "description": "T1 time",
        },
        "target_frequency": {
            "resolution": "database_optional",
            "user_override": "allowed",
            "default_value": None,
            "unit": "GHz",
            "description": "Qubit bare frequency",
            "qid_role": "target",
            "parameter_name": "qubit_frequency",
        },
        "shots": {"resolution": "default_only", "user_override": "allowed", "default_value": 1024},
    }
    assert info.output_parameters == ["t1"]


def test_a_rebound_name_drops_its_canonical_definition() -> None:
    module = ast.parse(
        "from qdash.plugin_sdk.canonical_params import t1, t2_echo, t2_star, pi_amplitude\n"
        "t1 = None\n"
        "t2_echo: object = compute()\n"
        "def t2_star(): ...\n"
        "pi_amplitude: object\n"
    )

    assert read_parameter_definitions(module) == {
        "pi_amplitude": {
            "name": "pi_amplitude",
            "unit": "a.u.",
            "description": "PI pulse amplitude",
        }
    }


def test_a_rebound_alias_drops_its_canonical_namespace(tmp_path: Path) -> None:
    task = _write(
        tmp_path / "tasks/lab/task.py",
        "from qdash.plugin_sdk import canonical_params as cp\n"
        "from qdash.plugin_sdk.canonical_params import t1 as decay\n"
        "cp = None\n"
        "decay, other = None, None\n\n"
        "class ShadowedTask:\n"
        '    name = "ShadowedTask"\n'
        "    input_spec = inputs(cp.t1, decay)\n"
        "    output_spec = outputs(cp.t1, decay)\n",
    )
    module = ast.parse(task.read_text())

    namespaces = collect_parameter_namespaces(module, task, ConstantCollector(()))
    result = extract_tasks_from_source(
        task.read_text(), "task.py", ConstantCollector(()), origin=task
    )

    assert namespaces == {}
    [info] = result.tasks
    assert info.input_parameters == {}
    assert info.output_parameters == []


def test_a_later_import_rebinds_an_alias_to_its_own_namespace(tmp_path: Path) -> None:
    root = tmp_path / "root"
    _write(root / "lab/__init__.py", "")
    _write(root / "lab/params.py", REGISTRY_SOURCE)
    module = ast.parse(
        "from qdash.plugin_sdk import canonical_params as p\n"
        "from lab import params as p\n"
        "from qdash.plugin_sdk import canonical_params as gone\n"
        "from lab import missing as gone\n"
    )

    namespaces = collect_parameter_namespaces(module, None, ConstantCollector(import_roots=(root,)))

    assert set(namespaces) == {"p"}
    assert set(namespaces["p"]) == {"qubit_frequency", "relaxation_time", "local"}


def test_each_task_class_resolves_the_bindings_of_its_own_position(tmp_path: Path) -> None:
    task = _write(
        tmp_path / "tasks/lab/task.py",
        "from qdash.plugin_sdk.canonical_params import t1\n"
        "from qdash.plugin_sdk import canonical_params as cp\n\n"
        "class Before:\n"
        '    name = "Before"\n'
        "    input_spec = inputs(t1, frequency=cp.qubit_frequency)\n"
        "    output_spec = outputs(t1)\n\n"
        "t1 = None\n"
        "cp = None\n\n"
        "class After:\n"
        '    name = "After"\n'
        "    input_spec = inputs(t1, frequency=cp.qubit_frequency)\n"
        "    output_spec = outputs(t1)\n\n"
        "from qdash.plugin_sdk.canonical_params import t2_echo as t1\n\n"
        "class Rebound:\n"
        '    name = "Rebound"\n'
        "    output_spec = outputs(t1)\n",
    )

    result = extract_tasks_from_source(
        task.read_text(), "task.py", ConstantCollector(()), origin=task
    )

    tasks = {info.name: info for info in result.tasks}
    assert set(tasks["Before"].input_parameters) == {"t1", "frequency"}
    assert tasks["Before"].input_parameters["t1"]["unit"] == "μs"
    assert tasks["Before"].output_parameters == ["t1"]
    assert tasks["After"].input_parameters == {}
    assert tasks["After"].output_parameters == []
    assert tasks["Rebound"].output_parameters == ["t2_echo"]
    # The module-end view keeps only what is still bound after the last statement.
    namespaces = collect_parameter_namespaces(
        ast.parse(task.read_text()), task, ConstantCollector(())
    )
    assert set(namespaces) == {MODULE_DEFINITIONS}
    assert set(namespaces[MODULE_DEFINITIONS]) == {"t1"}


def test_a_class_in_a_function_body_resolves_the_module_end_bindings(tmp_path: Path) -> None:
    # The function body runs when ``build()`` is called, after ``cp`` is imported, while a
    # class nested in a class body runs with its enclosing statement.
    task = _write(
        tmp_path / "tasks/lab/task.py",
        "def build():\n"
        "    class Deferred:\n"
        '        name = "Deferred"\n'
        "        input_spec = inputs(cp.t1)\n"
        "        output_spec = outputs(cp.t1)\n"
        "    return Deferred\n\n"
        "class Outer:\n"
        "    class Immediate:\n"
        '        name = "Immediate"\n'
        "        output_spec = outputs(cp.t1)\n\n"
        "from qdash.plugin_sdk import canonical_params as cp\n\n"
        "Task = build()\n",
    )

    result = extract_tasks_from_source(
        task.read_text(), "task.py", ConstantCollector(()), origin=task
    )

    tasks = {info.name: info for info in result.tasks}
    assert tasks["Deferred"].input_parameters["t1"]["unit"] == "μs"
    assert tasks["Deferred"].output_parameters == ["t1"]
    assert tasks["Immediate"].output_parameters == []
