"""QibocalEmulatorBackend contract, options, lifecycle, units, and parameter injection."""

from __future__ import annotations

import ast
import importlib.util
import math
from pathlib import Path

import pytest
from isolation import imported_modules, loaded_modules

from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    ConfigSyncCapability,
    ParameterExportCapability,
    WiringCapability,
)
from qdash.plugin_sdk.compatibility import is_sdk_api_compatible
from qdash_qibocal_emulator import units
from qdash_qibocal_emulator.backend import (
    MISSING_QIBOCAL_MESSAGE,
    QibocalEmulatorBackend,
    QibocalEmulatorOptions,
)
from qdash_qibocal_emulator.plugin import PLUGIN, REQUIRED_SDK_API_VERSION


def test_backend_passes_the_registry_contract():
    # An SDK-only environment (no QDash server) skips this check.
    registry = pytest.importorskip("qdash.workflow.backends.registry")
    validate_backend_name = registry.validate_backend_name
    validate_backend_target = registry.validate_backend_target
    assert validate_backend_name(QibocalEmulatorBackend.name) == "qibocal_emulator"
    assert (
        validate_backend_target("qibocal_emulator", QibocalEmulatorBackend)
        is QibocalEmulatorBackend
    )
    # The backend inherits its plugin's contract version instead of repeating it.
    assert QibocalEmulatorBackend.sdk_api_version is None
    assert PLUGIN.sdk_api_version == REQUIRED_SDK_API_VERSION == "1.3.0"
    assert is_sdk_api_compatible(REQUIRED_SDK_API_VERSION, current=PLUGIN_SDK_API_VERSION)


def test_backend_is_database_only():
    # No wiring file, MUX layout, or configuration repository: no capability declares one.
    assert not any(
        isinstance(capability, (ParameterExportCapability, ConfigSyncCapability, WiringCapability))
        for capability in QibocalEmulatorBackend.capabilities
    )


def test_importing_the_plugin_does_not_import_qibocal():
    modules = imported_modules(
        """
        import qdash_qibocal_emulator
        import qdash_qibocal_emulator.backend
        import qdash_qibocal_emulator.backend.emulator_model
        import qdash_qibocal_emulator.backend.wiring
        import qdash_qibocal_emulator.tasks.fits
        import qdash_qibocal_emulator.tasks
        """
    )
    assert "qdash_qibocal_emulator" in modules
    assert not modules & {"qibocal", "qibolab", "qibo"}


def test_options_default_to_the_emulator_platform():
    backend = QibocalEmulatorBackend({"chip_id": "emu"})
    assert backend.options == QibocalEmulatorOptions()
    assert backend.options.platform == "emulator"
    assert backend.options.nshots == 1024
    assert backend.options.relaxation_time is None
    assert not backend.is_connected


def test_options_are_read_from_backend_options():
    backend = QibocalEmulatorBackend(
        {
            "backend_options": {
                "platform": "my_emulator",
                "runcard": "/platforms",
                "nshots": 256,
                "relaxation_time": 50_000,
                "qubit_map": {"0": "q0"},
            }
        }
    )
    assert backend.options == QibocalEmulatorOptions(
        platform="my_emulator",
        runcard="/platforms",
        nshots=256,
        relaxation_time=50_000,
        qubit_map={"0": "q0"},
    )
    assert backend.target("0") == "q0"
    assert backend.target("1") == 1
    assert backend.target("QA") == "QA"


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"platfrom": "emulator"}, "Unknown qibocal_emulator backend_options: platfrom"),
        ({"platform": ""}, "platform must be a non-empty string"),
        ({"nshots": 0}, "nshots must be a positive integer"),
        ({"nshots": True}, "nshots must be a positive integer"),
        ({"relaxation_time": 1.5}, "relaxation_time must be a positive integer"),
        ({"runcard": 3}, "runcard must be a non-empty string"),
        ({"qubit_map": {"0": 1.5}}, "qubit_map must map qids"),
    ],
)
def test_invalid_options_are_rejected(options, message):
    with pytest.raises(ValueError, match=message):
        QibocalEmulatorBackend({"backend_options": options})


def test_connect_opens_one_session_and_disconnect_closes_it(make_backend, sessions):
    backend = make_backend(platform="emu_a")
    backend.connect()
    backend.connect()
    assert backend.is_connected
    assert len(sessions) == 1
    assert sessions[0].options.platform == "emu_a"
    assert backend.version() == "fake emulator (emu_a)"
    assert backend.get_instance() is sessions[0]

    backend.disconnect()
    assert not backend.is_connected
    assert sessions[0].closed
    backend.disconnect()


def test_get_instance_connects_on_demand(make_backend, sessions):
    backend = make_backend()
    assert backend.get_instance() is sessions[0]


@pytest.mark.skipif(importlib.util.find_spec("qibocal") is not None, reason="qibocal is installed")
def test_connect_without_qibocal_asks_to_install_the_plugin():
    backend = QibocalEmulatorBackend({"chip_id": "emu"})
    with pytest.raises(ImportError, match=r"plugins/qdash-qibocal-emulator\[backend\]"):
        backend.connect()
    assert not backend.is_connected
    assert "qdash-qibocal-emulator" in MISSING_QIBOCAL_MESSAGE
    assert backend.version() == "qibocal (not installed)"


def test_apply_qubit_parameters_converts_to_qibolab_units(make_backend, sessions):
    backend = make_backend(qubit_map={"3": "q3"})
    backend.apply_qubit_parameters(
        "3",
        {
            "readout_frequency": 7.25,
            "qubit_frequency": 5.1,
            "pi_amplitude": 0.2,
            "pi_duration": 40.0,
            "readout_amplitude": 0.05,
        },
    )
    assert sessions[0].applied == [
        (
            "q3",
            {
                "readout_frequency": 7.25e9,
                "qubit_frequency": 5.1e9,
                "pi_amplitude": 0.2,
                "pi_duration": 40.0,
                "readout_amplitude": 0.05,
            },
        )
    ]


def test_apply_without_parameters_does_not_connect(make_backend, sessions):
    backend = make_backend()
    backend.apply_qubit_parameters("0", {})
    assert sessions == []


@pytest.mark.parametrize(
    ("parameters", "error", "message"),
    [
        ({"t1": 30.0}, ValueError, "cannot be applied to a Qibolab platform"),
        ({"qubit_frequency": math.nan}, ValueError, "must be finite"),
        ({"qubit_frequency": "5.1"}, TypeError, "must be a number"),
    ],
)
def test_apply_rejects_unsupported_or_invalid_values(make_backend, parameters, error, message):
    with pytest.raises(error, match=message):
        make_backend().apply_qubit_parameters("0", parameters)


def test_run_protocol_fills_session_defaults(make_backend, sessions):
    backend = make_backend(nshots=128, relaxation_time=20_000)
    backend.run_protocol(
        "rabi_amplitude_signal",
        ["0"],
        {"min_amp": 0.0, "max_amp": 0.4, "step_amp": 0.1, "pulse_length": 40.0, "nshots": None},
    )
    name, targets, parameters = sessions[0].runs[0]
    assert name == "rabi_amplitude_signal"
    assert targets == [0]
    assert parameters["nshots"] == 128
    assert parameters["relaxation_time"] == 20_000

    backend.run_protocol("rabi_amplitude_signal", ["0"], {**parameters, "nshots": 64})
    assert sessions[0].runs[1][2]["nshots"] == 64


def test_calibration_data_without_a_bound_reader_reads_nothing():
    assert (
        QibocalEmulatorBackend({"chip_id": "emu", "project_id": "p"}).get_qubit_calibration_data(
            "0"
        )
        == {}
    )


def test_calibration_data_reads_the_bound_reader(store):
    store.data["0"] = {"t1": {"value": 40.0, "unit": "μs"}}
    backend = QibocalEmulatorBackend({"chip_id": "emu"})
    backend.bind_calibration_data_provider(store)

    assert backend.get_qubit_calibration_data("0") == {"t1": {"value": 40.0, "unit": "μs"}}
    assert backend.get_qubit_calibration_data("1") == {}


def _all_imports(path: Path) -> list[str]:
    modules = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None:
            modules.append(node.module)
            modules.extend(f"{node.module}.{alias.name}" for alias in node.names)
    return modules


def _qdash_imports(path: Path) -> list[str]:
    return [
        module for module in _all_imports(path) if module == "qdash" or module.startswith("qdash.")
    ]


TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "src" / "qdash_qibocal_emulator" / "templates"
# Flow templates are user flow source the worker runs as a QDash flow, so they import the
# public flow authoring API; nothing in the plugin package imports them.
TEMPLATE_QDASH_PACKAGES = ("qdash.calibration", "qdash.workflow")


def _is_template(path: Path) -> bool:
    return path.is_relative_to(TEMPLATES_DIR)


def _within(module: str, packages: tuple[str, ...]) -> bool:
    return any(module == package or module.startswith(f"{package}.") for package in packages)


def test_the_plugin_imports_only_the_plugin_sdk_from_qdash():
    src = Path(__file__).resolve().parents[1] / "src"
    violations = [
        f"{path.relative_to(src)}: {module}"
        for path in sorted(src.rglob("*.py"))
        if not _is_template(path)
        for module in _qdash_imports(path)
        if not _within(module, ("qdash.plugin_sdk",))
    ]
    assert not violations

    loaded = loaded_modules(
        """
        import qdash_qibocal_emulator.plugin
        import qdash_qibocal_emulator.manifest
        import qdash_qibocal_emulator.backend
        import qdash_qibocal_emulator.tasks.params
        import qdash_qibocal_emulator.tasks
        """
    )
    qdash_modules = {name for name in loaded if name.startswith("qdash.")}
    assert "qdash.plugin_sdk" in qdash_modules
    assert {name.split(".")[1] for name in qdash_modules} == {"plugin_sdk"}


def test_flow_templates_import_only_the_flow_authoring_api():
    templates = sorted(TEMPLATES_DIR.glob("*.py"))
    assert templates
    violations = [
        f"{path.name}: {module}"
        for path in templates
        for module in _qdash_imports(path)
        if module != "qdash" and not _within(module, TEMPLATE_QDASH_PACKAGES)
    ]
    assert not violations


def test_no_plugin_module_imports_the_flow_templates():
    src = Path(__file__).resolve().parents[1] / "src"
    importers = [
        str(path.relative_to(src))
        for path in sorted(src.rglob("*.py"))
        if not _is_template(path)
        and any(
            module == "qdash_qibocal_emulator.templates"
            or module.startswith("qdash_qibocal_emulator.templates.")
            for module in _all_imports(path)
        )
    ]
    assert not importers


def test_unit_helpers_round_trip():
    assert units.ghz_to_hz(5.1) == pytest.approx(5.1e9)
    assert units.hz_to_ghz(7.25e9) == pytest.approx(7.25)
    assert units.mhz_to_hz(20) == pytest.approx(2e7)
    assert units.ns_to_us(35_000) == pytest.approx(35.0)
    assert units.us_to_ns(35.0) == pytest.approx(35_000)
    assert units.ghz_range_to_hz((5.0, 5.2, 0.001)) == pytest.approx((5e9, 5.2e9, 1e6))
    assert list(units.hz_array_to_ghz([5e9, 6e9])) == pytest.approx([5.0, 6.0])
