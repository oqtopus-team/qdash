"""Canonical calibration parameters and the conformance check that keeps backends on them."""

from __future__ import annotations

import importlib
import textwrap
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

import qdash.plugin_sdk as sdk
from qdash.plugin_sdk import (
    CANONICAL_PARAMETERS,
    BaseBackend,
    BaseTask,
    InputParameterSpec,
    OutputParameterSpec,
    ParameterDef,
    PostProcessResult,
    PreProcessResult,
    RunResult,
    Unit,
    canonical_params,
    inputs,
    outputs,
)
from qdash.plugin_sdk.stability import TESTING_API_STABILITY, get_api_stability
from qdash.plugin_sdk.testing import (
    assert_canonical_parameter_conformance,
    assert_task_conforms,
    isolated_task_registry,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path


def test_registry_is_read_only_and_keyed_by_database_name() -> None:
    assert len(CANONICAL_PARAMETERS) >= 19
    for name, parameter in CANONICAL_PARAMETERS.items():
        assert parameter.name == name
        assert getattr(canonical_params, name) is parameter
        assert isinstance(parameter.unit, Unit), name
    with pytest.raises(TypeError):
        CANONICAL_PARAMETERS["t1"] = canonical_params.t2_echo  # ty: ignore[invalid-assignment]


def test_module_exports_every_definition() -> None:
    defined = {
        name for name, value in vars(canonical_params).items() if isinstance(value, ParameterDef)
    }

    assert defined == set(CANONICAL_PARAMETERS)
    assert set(canonical_params.__all__) == defined | {"CANONICAL_PARAMETERS"}


@pytest.mark.parametrize(
    ("name", "unit"),
    [
        ("qubit_frequency", Unit.GHz),
        ("ramsey_frequency", Unit.MHz),
        ("t1", Unit.us),
        ("t2_star", Unit.us),
        ("pi_amplitude", Unit.au),
        ("average_readout_fidelity", Unit.au),
        ("zx90_gate_fidelity", Unit.au),
    ],
)
def test_storage_units_match_the_existing_metrics(name: str, unit: Unit) -> None:
    assert CANONICAL_PARAMETERS[name].unit is unit
    assert CANONICAL_PARAMETERS[name].value_type == "float"


def test_package_reexports_the_registry_as_experimental() -> None:
    assert sdk.CANONICAL_PARAMETERS is canonical_params.CANONICAL_PARAMETERS
    assert {"CANONICAL_PARAMETERS", "canonical_params"} <= set(sdk.__all__)
    assert get_api_stability("CANONICAL_PARAMETERS") == "experimental"
    assert get_api_stability("canonical_params") == "experimental"
    assert TESTING_API_STABILITY["assert_canonical_parameter_conformance"] == "experimental"


class _CanonicalTaskBase(BaseTask):
    backend = "canonical_lab"
    task_type = "qubit"

    @override
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        return PreProcessResult()

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=None)

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        return PostProcessResult(output_parameters=self.output_parameters)


@pytest.fixture
def isolated() -> Iterator[None]:
    with isolated_task_registry():
        yield


@pytest.mark.usefixtures("isolated")
def test_tasks_built_from_canonical_definitions_conform() -> None:
    class Canonical(_CanonicalTaskBase):
        name = "Canonical"
        input_spec: ClassVar[Mapping[str, InputParameterSpec]] = inputs(
            canonical_params.qubit_frequency,
            target_t1=canonical_params.t1.role("target"),
            shots=InputParameterSpec.default_only(default=1024),
            readout_amplitude=InputParameterSpec.default_only(default=0.1, unit=Unit.none),
        )
        output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = outputs(
            canonical_params.qubit_frequency.publish("control_frequency"),
            local=OutputParameterSpec(unit=Unit.ns),
        )

    assert assert_task_conforms(Canonical) is None


@pytest.mark.usefixtures("isolated")
def test_publish_targets_replace_the_output_key_as_the_stored_name() -> None:
    # The output stores only ``custom_t1``, so the canonical ``t1`` unit does not apply.
    class LocalT1(_CanonicalTaskBase):
        name = "LocalT1"
        output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
            "t1": OutputParameterSpec(unit=Unit.ns, publish_targets=("custom_t1",))
        }

    assert assert_task_conforms(LocalT1) is None


@pytest.mark.parametrize(
    ("input_spec", "output_spec", "message"),
    [
        (
            {},
            {"t1": OutputParameterSpec(unit=Unit.ns)},
            r"output 't1' declares unit 'ns', but the canonical parameter 't1' is stored in 'μs'",
        ),
        (
            {"decay": InputParameterSpec.required_database(unit=Unit.ns, parameter_name="t1")},
            {},
            r"input 'decay' \(as 't1'\) declares unit 'ns'",
        ),
        (
            {
                "frequency": InputParameterSpec.database_or_default(
                    default=5.0,
                    unit=Unit.GHz,
                    parameter_name="frequency",
                    fallback_parameter_names=("ramsey_frequency",),
                )
            },
            {},
            r"input 'frequency' \(as 'ramsey_frequency'\) declares unit 'GHz'",
        ),
        (
            {},
            {"qubit": OutputParameterSpec(unit=Unit.MHz, publish_targets=("qubit_frequency",))},
            r"output 'qubit' \(as 'qubit_frequency'\) declares unit 'MHz'",
        ),
        (
            {},
            {"pi_amplitude": OutputParameterSpec(unit=Unit.au, value_type="int")},
            r"output 'pi_amplitude' declares value_type 'int', but the canonical parameter",
        ),
    ],
)
@pytest.mark.usefixtures("isolated")
def test_tasks_that_store_canonical_parameters_differently_fail(
    input_spec: dict[str, InputParameterSpec],
    output_spec: dict[str, OutputParameterSpec],
    message: str,
) -> None:
    attributes: dict[str, Any] = {
        "name": "Drifted",
        "input_spec": input_spec,
        "output_spec": output_spec,
    }
    drifted = type("Drifted", (_CanonicalTaskBase,), attributes)

    with pytest.raises(AssertionError, match=message):
        assert_task_conforms(drifted)


CANONICAL_LAB_FILES = {
    "__init__.py": "",
    "plugin.py": """
        from qdash.plugin_sdk import BackendSpec, PluginSpec, TaskSpec

        PLUGIN = PluginSpec(
            id="canonical-lab",
            name="Canonical lab",
            version="0.1.0",
            sdk_api_version="1.0.0",
            backends=(
                BackendSpec(
                    name="canonical_lab",
                    adapter="canonical_lab.backend:Backend",
                    task_modules=("canonical_lab.tasks",),
                ),
            ),
            tasks=(TaskSpec(backend="other_lab", modules=("canonical_lab.extra",)),),
        )
    """,
    "tasks.py": """
        from qdash.plugin_sdk import BaseTask, outputs
        from qdash.plugin_sdk.canonical_params import t1


        class CheckT1(BaseTask):
            name = "CheckT1"
            backend = "canonical_lab"
            task_type = "qubit"
            output_spec = outputs(t1)

            def preprocess(self, backend, qid): ...
            def run(self, backend, qid): ...
            def postprocess(self, backend, execution_id, run_result, qid): ...
    """,
    "extra.py": """
        from qdash.plugin_sdk import BaseTask, OutputParameterSpec, Unit


        class CheckT2(BaseTask):
            name = "CheckT2"
            backend = "other_lab"
            task_type = "qubit"
            output_spec = {"t2_echo": OutputParameterSpec(unit=UNIT)}

            def preprocess(self, backend, qid): ...
            def run(self, backend, qid): ...
            def postprocess(self, backend, execution_id, run_result, qid): ...
    """,
}


def _canonical_lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, t2_unit: str) -> Any:
    package = tmp_path / "canonical_lab"
    package.mkdir()
    for filename, source in CANONICAL_LAB_FILES.items():
        text = textwrap.dedent(source).replace("UNIT", f"Unit.{t2_unit}")
        (package / filename).write_text(text, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    return importlib.import_module("canonical_lab.plugin").PLUGIN


def test_plugin_check_imports_every_task_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_task_registry("canonical_lab"):
        plugin = _canonical_lab(tmp_path, monkeypatch, "us")
        checked = assert_canonical_parameter_conformance(plugin)

    assert checked == (("canonical_lab", "CheckT1"), ("other_lab", "CheckT2"))


def test_plugin_check_names_the_drifted_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        isolated_task_registry("canonical_lab"),
        pytest.raises(AssertionError, match=r"Task 'CheckT2' \(CheckT2\) output 't2_echo'"),
    ):
        assert_canonical_parameter_conformance(_canonical_lab(tmp_path, monkeypatch, "ns"))


def test_plugin_check_fails_when_declared_modules_register_no_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without package names the inner block keeps the imported modules, which do not
    # register again, so a retry must fail instead of passing with nothing checked.
    with isolated_task_registry("canonical_lab"):
        plugin = _canonical_lab(tmp_path, monkeypatch, "ns")
        with isolated_task_registry(), pytest.raises(AssertionError, match="CheckT2"):
            assert_canonical_parameter_conformance(plugin)
        with (
            isolated_task_registry(),
            pytest.raises(AssertionError, match=r"register no task for backend 'canonical_lab'"),
        ):
            assert_canonical_parameter_conformance(plugin)
