"""The plugin contracts behave as QDash relies on, with or without the server installed."""

from __future__ import annotations

import importlib.util
import math
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BackendManifest,
    BaseBackend,
    BaseTask,
    ChipSetupSpec,
    ConfigPreset,
    ConfigTreeSpec,
    InputParameterSpec,
    OutputParameterModel,
    ParameterDef,
    ParameterYamlSyncSpec,
    PostProcessResult,
    RunParameterModel,
    RunParameterSpec,
    RunResult,
    TaskResultParameters,
    TaskResultProvider,
    TaskWarning,
    Unit,
    convert_unit,
    inputs,
    outputs,
    parse_unit,
    unit_family,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

    from qdash.plugin_sdk import ChipSetupRequest

QUBIT_FREQUENCY = ParameterDef(name="qubit_frequency", unit=Unit.GHz, description="Frequency")
T1 = ParameterDef(name="t1", unit=Unit.us, description="T1 time")


class StubBackend(BaseBackend):
    name = "plugin_sdk_stub"

    def __init__(self) -> None:
        self.connected = False

    @override
    def connect(self) -> None:
        self.connected = True

    @override
    def disconnect(self) -> None:
        self.connected = False

    @property
    @override
    def is_connected(self) -> bool:
        return self.connected

    @override
    def version(self) -> str:
        return "stub 1.0"

    @override
    def get_instance(self) -> object:
        return self


class StubTask(BaseTask):
    name = "PluginSdkStubTask"
    backend = "plugin_sdk_stub"
    task_type = "qubit"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = inputs(
        QUBIT_FREQUENCY, t1=T1.optional()
    )
    output_spec = outputs(T1)
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "shots": RunParameterSpec(unit=Unit.none, value_type="int", default=1024),
        "delays": RunParameterSpec(unit=Unit.ns, value_type="range", default=(0, 100, 50)),
    }

    @override
    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        pass

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result={"qid": qid})

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return PostProcessResult(output_parameters=self.output_parameters)


class RecordingProvider:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def get_qubit_calibration_data(self, qid: str) -> Mapping[str, Any]:
        self.calls.append(("qubit", qid))
        return {"qubit_frequency": {"value": 5.1, "unit": "GHz"}}

    def get_coupling_calibration_data(self, qid: str) -> Mapping[str, Any]:
        self.calls.append(("coupling", qid))
        return {"zx90_gate_fidelity": {"value": 0.99, "unit": ""}}


@pytest.mark.parametrize(
    ("value", "source", "target", "expected"),
    [
        (5.0, Unit.GHz, Unit.MHz, 5000.0),
        (7250.0, "MHz", "GHz", 7.25),
        (0.1, "GHz", "Hz", 100_000_000.0),
        (25.5, Unit.us, Unit.ns, 25500.0),
        (25.5, "us", "ns", 25500.0),
        (25.5, "µs", "ns", 25500.0),
        (40, "ns", "μs", 0.04),
        (3, "ms", "s", 0.003),
        (1, "s", "ms", 1000.0),
        (1.5, "kHz", "kHz", 1.5),
    ],
)
def test_convert_unit_scales_by_exact_powers_of_ten(
    value: float, source: Unit | str, target: Unit | str, expected: float
) -> None:
    assert convert_unit(value, source, target) == expected


@pytest.mark.parametrize(
    ("value", "source", "target"),
    [
        (True, "GHz", "MHz"),
        (math.nan, "GHz", "MHz"),
        (math.inf, "ns", "us"),
        ("5", "GHz", "MHz"),
        (1.0, "GHz", "ns"),
        (1.0, "parsec", "ns"),
        (1.0, "KHz", "Hz"),
        (1.0, "a.u.", "a.u."),
        (1.0, "dB", "dB"),
    ],
)
def test_convert_unit_rejects_invalid_values_and_units(
    value: object, source: str, target: str
) -> None:
    with pytest.raises(ValueError, match=r"."):
        convert_unit(value, source, target)  # ty: ignore[invalid-argument-type]


def test_unit_helpers_accept_microsecond_spellings() -> None:
    assert parse_unit(" us ") is Unit.us
    assert parse_unit("µs") is Unit.us
    assert unit_family("μs") == "time"
    assert unit_family(Unit.MHz) == "frequency"
    assert unit_family("a.u.") is None


def test_parameter_builders_produce_specs_and_runtime_models() -> None:
    task = StubTask()

    assert StubTask.input_spec["qubit_frequency"].resolution == "database_required"
    assert StubTask.input_spec["t1"].resolution == "database_optional"
    assert StubTask.output_spec["t1"].unit is Unit.us
    assert task.input_parameters["qubit_frequency"].unit == Unit.GHz
    assert task.output_parameters["t1"].value == 0
    assert task.run_parameters["shots"].get_value() == 1024
    assert task.run_parameters["delays"].get_value() == range(0, 100, 50)
    assert task.input_parameters["t1"].calibrated_at.tzinfo is not None


def test_parameter_builders_reject_duplicate_and_mismatched_entries() -> None:
    with pytest.raises(ValueError, match="more than once"):
        inputs(QUBIT_FREQUENCY, qubit_frequency=QUBIT_FREQUENCY)
    with pytest.raises(TypeError, match="output-only"):
        inputs(T1.publish("t1_average"))
    with pytest.raises(ValueError, match="must be published as"):
        outputs(other=T1)


def test_run_parameter_sweeps_need_numpy_only_when_evaluated() -> None:
    model = RunParameterModel(value_type="np.linspace", value=(0, 1, 3))
    if importlib.util.find_spec("numpy") is None:
        pytest.skip("numpy is not installed")

    assert list(model.get_value()) == [0.0, 0.5, 1.0]


def test_task_registers_and_overrides_are_validated() -> None:
    task = StubTask({"run": {"shots": 64}, "input": {"qubit_frequency": "5.2"}})

    assert BaseTask.registry["plugin_sdk_stub"]["PluginSdkStubTask"] is StubTask
    assert task.run_overrides == {"shots": 64}
    assert task.input_overrides == {"qubit_frequency": 5.2}
    assert task.is_qubit_task()
    assert not StubTask.supports_batch_run()
    with pytest.raises(ValueError, match="does not declare run parameter"):
        StubTask({"run": {"unknown": 1}})


def test_task_params_apply_shared_run_values_run_and_input() -> None:
    task = StubTask(
        {
            "run_parameters": {"shots": {"value": 256}, "other_task_setting": {"value": 1}},
            "run": {},
            "input": {"qubit_frequency": {"value": 5.2}},
        }
    )

    assert task.run_parameters["shots"].value == 256
    assert task.run_overrides == {}
    assert "other_task_setting" not in task.run_parameters
    assert task.input_overrides == {"qubit_frequency": 5.2}

    explicit = StubTask({"run_parameters": {"shots": {"value": 256}}, "run": {"shots": 64}})

    assert explicit.run_parameters["shots"].value == 64
    assert explicit.run_overrides == {"shots": 64}


@pytest.mark.parametrize(
    ("params", "replacements"),
    [
        ({"input_parameters": {"shots": {"value": 64}}}, "input_parameters -> run_parameters"),
        ({"calibration_inputs": {"qubit_frequency": 5.2}}, "calibration_inputs -> input"),
        ({"input_parameters": {}, "run_parameters": {}}, "input_parameters -> run_parameters"),
        ({"calibration_inputs": {}, "input": {}}, "calibration_inputs -> input"),
        (
            {"input_parameters": {}, "calibration_inputs": {}},
            "input_parameters -> run_parameters; calibration_inputs -> input",
        ),
    ],
)
def test_task_params_reject_removed_keys(params: dict[str, Any], replacements: str) -> None:
    with pytest.raises(ValueError, match=f"no longer accept .*: {replacements}$"):
        StubTask(params)


def test_backend_reads_no_calibration_until_a_provider_is_bound() -> None:
    backend = StubBackend()

    assert backend.get_qubit_calibration_data("0") == {}
    assert backend.get_coupling_calibration_data("0-1") == {}

    provider = RecordingProvider()
    backend.bind_calibration_data_provider(provider)

    assert backend.get_qubit_calibration_data("0")["qubit_frequency"]["value"] == 5.1
    assert backend.get_coupling_calibration_data("0-1")["zx90_gate_fidelity"]["value"] == 0.99
    assert provider.calls == [("qubit", "0"), ("coupling", "0-1")]
    assert StubBackend().get_qubit_calibration_data("0") == {}


class TaskResultRecordingProvider(RecordingProvider):
    def get_task_result_parameters(self, task_id: str) -> TaskResultParameters | None:
        self.calls.append(("task_result", task_id))
        if task_id != "rabi-task":
            return None
        return TaskResultParameters(
            input_parameters={},
            run_parameters={"readout_duration": {"value": 1024.0}},
        )


def test_backend_reads_task_results_only_from_a_task_result_provider() -> None:
    backend = StubBackend()
    assert backend.get_task_result_parameters("rabi-task") is None

    backend.bind_calibration_data_provider(RecordingProvider())
    assert backend.get_task_result_parameters("rabi-task") is None

    provider = TaskResultRecordingProvider()
    backend.bind_calibration_data_provider(provider)

    assert isinstance(provider, TaskResultProvider)
    assert backend.get_task_result_parameters("rabi-task") == {
        "input_parameters": {},
        "run_parameters": {"readout_duration": {"value": 1024.0}},
    }
    assert backend.get_task_result_parameters("missing") is None
    assert provider.calls == [("task_result", "rabi-task"), ("task_result", "missing")]


def test_backend_defaults_describe_a_backend_without_constraints() -> None:
    backend = StubBackend()

    assert backend.accepts_task(StubTask())
    assert backend.get_capabilities() == ()


def test_post_process_result_accepts_any_figure_object() -> None:
    class Figure:
        pass

    figure = Figure()
    result = PostProcessResult(
        output_parameters={"t1": OutputParameterModel(value=40.0, unit="μs")},
        figures=[figure, {"data": []}],
        warnings=[TaskWarning(code="weak_fit", message="Weak fit")],
    )
    second = PostProcessResult(output_parameters={})

    assert result.figures[0] is figure
    assert result.output_parameters["t1"].value == 40.0
    second.figures.append(figure)
    assert PostProcessResult(output_parameters={}).figures == []


def _yaml_sync(calls: list[tuple[object, ...]]) -> ParameterYamlSyncSpec:
    def names(parameters: dict[str, Any]) -> set[str]:
        return {f"{name}.yaml" for name in parameters}

    @contextmanager
    def apply(
        params_dir: Path, qid: str, label: str, parameters: dict[str, Any]
    ) -> Generator[None]:
        calls.append(("enter", params_dir, qid, label, parameters))
        yield
        calls.append(("exit",))

    return ParameterYamlSyncSpec(file_names_resolver=names, applier=apply)


def test_manifest_publishes_no_config_presets_by_default() -> None:
    assert BackendManifest(name="plain").config_presets == ()


def test_manifest_contributes_no_tasks_templates_or_topologies_by_default() -> None:
    manifest = BackendManifest(name="plain")

    assert manifest.bundled_task_module is None
    assert manifest.bundled_task_catalog_resolver is None
    assert manifest.flow_templates_dir_resolver is None
    assert manifest.resolve_flow_templates_dir() is None
    assert manifest.topologies_dir_resolver is None
    assert manifest.resolve_topologies_dir() is None


def test_manifest_resolves_its_topologies_directory(tmp_path: Path) -> None:
    manifest = BackendManifest(name="lab", topologies_dir_resolver=lambda: tmp_path)

    assert manifest.resolve_topologies_dir() == tmp_path


def test_manifest_resolves_its_flow_templates_directory(tmp_path: Path) -> None:
    manifest = BackendManifest(
        name="lab",
        bundled_task_module="lab.tasks",
        bundled_task_catalog_resolver=lambda: tmp_path / "task_catalog.json",
        flow_templates_dir_resolver=lambda: tmp_path,
    )

    assert manifest.bundled_task_module == "lab.tasks"
    assert manifest.resolve_bundled_task_catalog() == tmp_path / "task_catalog.json"
    assert manifest.resolve_flow_templates_dir() == tmp_path


def _write_chip(staging: Path, request: ChipSetupRequest) -> None:
    return None


def _write_preset(staging: Path, request: ChipSetupRequest, preset: ConfigPreset) -> None:
    return None


def test_config_preset_carries_its_value_generators() -> None:
    preset = ConfigPreset(
        preset_id="lab_virtual",
        name="Virtual lab device",
        description="Four simulated qubits.",
        deployment_backend="lab",
        topology_id="square-lattice-mux-4",
        n_qubits=4,
        mux_count=1,
        workflow_template_id="lab_bring_up",
        param_value_generators=(("readout_amplitude.yaml", lambda qubit: 0.1 * qubit),),
    )
    manifest = BackendManifest(
        name="lab",
        capabilities=(
            ConfigTreeSpec(),
            ChipSetupSpec(writer=_write_chip, preset_writer=_write_preset, presets=(preset,)),
        ),
    )

    assert manifest.config_presets == (preset,)
    assert [(name, value(2)) for name, value in preset.param_value_generators] == [
        ("readout_amplitude.yaml", pytest.approx(0.2))
    ]
    without_values = ConfigPreset(
        preset_id="bare",
        name="Bare",
        description="",
        deployment_backend="lab",
        topology_id="t",
        n_qubits=1,
        mux_count=1,
        workflow_template_id="w",
    )
    assert without_values.param_value_generators == ()
    with pytest.raises(ValueError, match="may publish only its own presets"):
        BackendManifest(
            name="other_lab",
            capabilities=(
                ConfigTreeSpec(),
                ChipSetupSpec(
                    writer=_write_chip, preset_writer=_write_preset, presets=(without_values,)
                ),
            ),
        )


@pytest.mark.parametrize(
    "manifest",
    [
        BackendManifest(name="plain"),
        BackendManifest(
            name="sync_without_hooks",
            capabilities=(ConfigTreeSpec(), ParameterYamlSyncSpec()),
        ),
    ],
)
def test_manifest_without_yaml_sync_maps_no_files_and_writes_nothing(
    manifest: BackendManifest,
) -> None:
    parameters = {"readout_frequency": {"value": 10.0}}

    assert manifest.resolve_parameter_yaml_file_names(parameters) == set()
    with manifest.apply_parameter_yaml_update(Path("params"), "4", "Q04", parameters):
        pass


def test_manifest_with_yaml_sync_delegates_to_its_hooks() -> None:
    calls: list[tuple[object, ...]] = []
    manifest = BackendManifest(name="lab", capabilities=(ConfigTreeSpec(), _yaml_sync(calls)))
    parameters = {"readout_frequency": {"value": 10.0}}

    names = manifest.resolve_parameter_yaml_file_names(parameters)
    with manifest.apply_parameter_yaml_update(Path("params"), "4", "Q04", parameters):
        calls.append(("body",))

    assert names == {"readout_frequency.yaml"}
    assert calls == [
        ("enter", Path("params"), "4", "Q04", parameters),
        ("body",),
        ("exit",),
    ]
