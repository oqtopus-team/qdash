"""TergiteEmulatorBackend contract, options, lifecycle, qubit mapping, and serial execution."""

from __future__ import annotations

import ast
import importlib.util
import math
import sys
import threading
from pathlib import Path

import pytest
from fake_session import ConcurrencyTracker
from isolation import imported_modules, loaded_modules

from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    ConfigSyncCapability,
    ParameterExportCapability,
    WiringCapability,
)
from qdash.plugin_sdk.compatibility import is_sdk_api_compatible
from qdash_tergite_emulator.backend import (
    MISSING_TERGITE_MESSAGE,
    TergiteEmulatorBackend,
    TergiteEmulatorOptions,
    records,
)
from qdash_tergite_emulator.plugin import PLUGIN, REQUIRED_SDK_API_VERSION

HAS_TERGITE = importlib.util.find_spec("tergite_tuner") is not None


def test_backend_passes_the_registry_contract():
    # An SDK-only environment (no QDash server) skips this check.
    registry = pytest.importorskip("qdash.workflow.backends.registry")
    validate_backend_name = registry.validate_backend_name
    validate_backend_target = registry.validate_backend_target
    assert validate_backend_name(TergiteEmulatorBackend.name) == "tergite_emulator"
    assert (
        validate_backend_target("tergite_emulator", TergiteEmulatorBackend)
        is TergiteEmulatorBackend
    )
    # The backend inherits its plugin's contract version instead of repeating it.
    assert TergiteEmulatorBackend.sdk_api_version is None
    assert PLUGIN.sdk_api_version == REQUIRED_SDK_API_VERSION == "1.3.0"
    assert is_sdk_api_compatible(REQUIRED_SDK_API_VERSION, current=PLUGIN_SDK_API_VERSION)


def test_backend_is_database_only():
    # No wiring file, MUX layout, or configuration repository: no capability declares one.
    assert not any(
        isinstance(capability, (ParameterExportCapability, ConfigSyncCapability, WiringCapability))
        for capability in TergiteEmulatorBackend.capabilities
    )


def test_importing_the_plugin_does_not_import_tergite():
    modules = imported_modules(
        """
        import qdash_tergite_emulator
        import qdash_tergite_emulator.backend
        import qdash_tergite_emulator.units
        import qdash_tergite_emulator.tasks
        """
    )
    assert "qdash_tergite_emulator" in modules
    assert not modules & {"tergite_tuner", "quantify_scheduler", "xarray", "matplotlib"}


def test_options_default_to_dummy_mode():
    backend = TergiteEmulatorBackend({"chip_id": "emu"})
    assert backend.options == TergiteEmulatorOptions()
    assert backend.options.cluster_mode == "dummy"
    assert backend.options.save_plot is True
    assert backend.options.keep_data_files is False
    assert backend.options.device_config is None
    assert backend.options.data_dir is None
    assert not backend.is_connected


def test_options_are_read_from_backend_options():
    backend = TergiteEmulatorBackend(
        {
            "backend_options": {
                "cluster_mode": "dummy",
                "device_config": "/configs/device_config.toml",
                "cluster_config": "/configs/cluster_config.json",
                "node_config": "/configs/node_config.toml",
                "qubit_map": {"0": "q16", "A": "q03"},
                "save_plot": False,
                "keep_data_files": True,
                "data_dir": "/data/tergite",
            }
        }
    )
    assert backend.options == TergiteEmulatorOptions(
        device_config="/configs/device_config.toml",
        cluster_config="/configs/cluster_config.json",
        node_config="/configs/node_config.toml",
        qubit_map={"0": "q16", "A": "q03"},
        save_plot=False,
        keep_data_files=True,
        data_dir="/data/tergite",
    )


@pytest.mark.parametrize(
    ("qid", "expected"),
    [("0", "q00"), ("6", "q06"), ("12", "q12"), ("123", "q123"), ("q07", "q07")],
)
def test_unmapped_qids_become_tergite_names(qid, expected):
    assert TergiteEmulatorBackend({}).resolve_qubit(qid) == expected


def test_the_qubit_map_wins_over_the_default_names():
    backend = TergiteEmulatorBackend({"backend_options": {"qubit_map": {"0": "q16", "A": "q03"}}})
    assert backend.resolve_qubit("0") == "q16"
    assert backend.resolve_qubit("A") == "q03"
    assert backend.resolve_qubit("1") == "q01"


@pytest.mark.parametrize("qid", ["QA", "q", "q0a", "-1", ""])
def test_unmappable_qids_are_rejected(qid):
    with pytest.raises(ValueError, match="no Tergite qubit name"):
        TergiteEmulatorBackend({}).resolve_qubit(qid)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"clustermode": "dummy"}, "Unknown tergite_emulator backend_options: clustermode"),
        ({"cluster_mode": "real"}, "cluster_mode must be 'dummy'"),
        ({"cluster_mode": "re_analyse"}, "never drives real hardware"),
        ({"device_config": ""}, "device_config must be a non-empty string"),
        ({"cluster_config": 3}, "cluster_config must be a non-empty string"),
        ({"node_config": "  "}, "node_config must be a non-empty string"),
        ({"data_dir": ["/data"]}, "data_dir must be a non-empty string"),
        ({"qubit_map": ["q00"]}, "qubit_map must map qids"),
        ({"qubit_map": {"0": 0}}, "must be a Tergite qubit name"),
        ({"qubit_map": {"0": "Q0"}}, "must be a Tergite qubit name"),
        ({"qubit_map": {"0": "q_0"}}, "must be a Tergite qubit name"),
        ({"save_plot": "yes"}, "save_plot must be true or false"),
        ({"save_plot": 1}, "save_plot must be true or false"),
        ({"keep_data_files": 0}, "keep_data_files must be true or false"),
    ],
)
def test_invalid_options_are_rejected(options, message):
    with pytest.raises(ValueError, match=message):
        TergiteEmulatorBackend({"backend_options": options})


def test_connect_opens_one_session_and_disconnect_closes_it(make_backend, sessions):
    backend = make_backend(save_plot=False)
    backend.connect()
    backend.connect()
    assert backend.is_connected
    assert len(sessions) == 1
    assert sessions[0].options.save_plot is False
    assert backend.version() == "fake tergite (dummy)"
    assert backend.get_instance() is sessions[0]

    backend.disconnect()
    assert not backend.is_connected
    assert sessions[0].closed
    backend.disconnect()


def test_get_instance_connects_on_demand(make_backend, sessions):
    backend = make_backend()
    assert backend.get_instance() is sessions[0]


@pytest.mark.skipif(HAS_TERGITE, reason="tergite-tuner is installed")
def test_connect_without_tergite_asks_for_the_backend_extra():
    backend = TergiteEmulatorBackend({"chip_id": "emu"})
    with pytest.raises(ImportError, match=r"plugins/qdash-tergite-emulator\[backend\]"):
        backend.connect()
    assert not backend.is_connected
    assert "Python >=3.13,<3.14" in MISSING_TERGITE_MESSAGE
    assert "QDash worker environment" in MISSING_TERGITE_MESSAGE
    assert "<3.13" not in MISSING_TERGITE_MESSAGE
    assert backend.version() == "tergite-tuner (not installed)"


def test_a_failing_runtime_import_reports_the_install_hint(monkeypatch):
    # A None entry in sys.modules makes the import raise ImportError, as a missing package does.
    monkeypatch.setitem(sys.modules, "qdash_tergite_emulator.backend.runtime", None)
    backend = TergiteEmulatorBackend({"chip_id": "emu"})
    with pytest.raises(ImportError, match=r"needs tergite-tuner>=2026\.10,<2027") as excinfo:
        backend.connect()
    assert isinstance(excinfo.value.__cause__, ImportError)
    assert not backend.is_connected


def test_apply_parameters_converts_to_tergite_paths_and_units(make_backend, sessions):
    backend = make_backend(qubit_map={"3": "q13"})
    backend.apply_parameters(
        "3",
        {
            "readout_frequency": 6.15,
            "qubit_frequency": 4.44,
            "pi_amplitude": 0.5,
            "pi_duration": 28.0,
            "t1": 60.0,
        },
    )
    [(target, state)] = sessions[0].applied
    assert target == "q13"
    assert state == {
        "clock_freqs:readout": pytest.approx(6.15e9),
        "clock_freqs:f01": pytest.approx(4.44e9),
        "rxy:amp180": pytest.approx(0.5),
        "rxy:duration": pytest.approx(28e-9),
        "t1_time": pytest.approx(60.0),
    }


def test_apply_without_parameters_still_replaces_the_qubit_state(make_backend, sessions):
    backend = make_backend()
    backend.apply_parameters("0", {"readout_frequency": 6.15})
    backend.apply_parameters("0", {})
    assert sessions[0].applied == [
        ("q00", {"clock_freqs:readout": pytest.approx(6.15e9)}),
        ("q00", {}),
    ]
    assert sessions[0].state["q00"] == {}


@pytest.mark.parametrize(
    ("parameters", "error", "message"),
    [
        ({"readout_amplitude": 0.1}, ValueError, "has no Tergite Tuner counterpart"),
        ({"qubit_frequency": math.nan}, ValueError, "must be finite"),
        ({"qubit_frequency": math.inf}, ValueError, "must be finite"),
        ({"qubit_frequency": "4.4"}, TypeError, "must be a number"),
        ({"pi_amplitude": True}, TypeError, "must be a number"),
    ],
)
def test_apply_rejects_unsupported_or_invalid_values(
    make_backend, sessions, parameters, error, message
):
    with pytest.raises(error, match=message):
        make_backend().apply_parameters("0", parameters)
    # Invalid values are refused before a session opens.
    assert sessions == []


def test_run_node_applies_its_parameters_then_runs(make_backend, sessions):
    backend = make_backend()
    backend.apply_parameters("0", {"readout_frequency": 6.0})
    output = backend.run_node("qubit_01_spectroscopy", "0", parameters={"readout_frequency": 6.15})
    assert sessions[0].applied[-1] == ("q00", {"clock_freqs:readout": pytest.approx(6.15e9)})
    assert output.transmon_result["clock_freqs:readout"] == pytest.approx(6.15e9)
    # Empty parameters still replace the qubit's state, so nothing carries over.
    with pytest.raises(ValueError, match="undefined"):
        backend.run_node("qubit_01_spectroscopy", "0", parameters={})
    assert sessions[0].state["q00"] == {}


def test_run_node_refuses_invalid_parameters_before_running(make_backend, sessions):
    backend = make_backend()
    backend.connect()
    with pytest.raises(ValueError, match="must be finite"):
        backend.run_node("resonator_spectroscopy", "0", parameters={"readout_frequency": math.nan})
    assert sessions[0].applied == []
    assert sessions[0].runs == []


def test_check_parameters_validates_without_a_session(make_backend, sessions):
    backend = make_backend()
    backend.check_parameters("0", {"readout_frequency": 6.15})
    with pytest.raises(TypeError, match="must be a number"):
        backend.check_parameters("0", {"pi_amplitude": True})
    with pytest.raises(ValueError, match="no Tergite qubit name"):
        backend.check_parameters("QA", {})
    assert sessions == []


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"rxy:amp180": 0.5}, 20e-9),
        ({"rxy:amp180": 0.5, "rxy:duration": None}, 20e-9),
        ({"rxy:amp180": 0.5, "rxy:duration": 36e-9}, 36e-9),
    ],
)
def test_the_effective_pulse_duration_falls_back_to_the_transmon_default(record, expected):
    original = dict(record)
    effective = records.with_effective_rxy_duration(record, 20e-9)
    assert effective["rxy:duration"] == pytest.approx(expected)
    assert effective["rxy:amp180"] == 0.5
    assert record == original


def test_records_flatten_to_colon_paths():
    assert records.flatten_record(
        {"clock_freqs": {"readout": 6.15e9, "f01": 4.44e9}, "t1_time": 60.0, "rxy": {}}
    ) == {"clock_freqs:readout": 6.15e9, "clock_freqs:f01": 4.44e9, "t1_time": 60.0}


def test_run_node_resolves_the_tergite_qubit(make_backend, sessions):
    backend = make_backend(qubit_map={"5": "q21"})
    output = backend.run_node("resonator_spectroscopy", "5")
    assert output.target == "q21"
    assert sessions[0].runs[0][:2] == ("resonator_spectroscopy", "q21")


def test_runs_from_several_threads_never_overlap(make_backend, sessions):
    backend = make_backend()
    backend.connect()
    sessions[0].delay = 0.02
    errors: list[Exception] = []

    def run(qid: str) -> None:
        try:
            backend.run_node("resonator_spectroscopy", qid)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=run, args=(str(qid),)) for qid in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(sessions[0].runs) == 6
    assert sessions[0].tracker.max_active == 1


def test_two_backends_in_one_process_never_run_at_once(make_backend, sessions):
    # Tergite's instrument names are process-global, so the lock must span instances.
    first, second = make_backend(), make_backend()
    first.connect()
    second.connect()
    shared = ConcurrencyTracker()
    for session in sessions:
        session.tracker = shared
        session.delay = 0.02
    errors: list[Exception] = []

    def run(backend: TergiteEmulatorBackend, qid: str) -> None:
        try:
            backend.run_node("resonator_spectroscopy", qid)
        except Exception as e:
            errors.append(e)

    threads = [
        threading.Thread(target=run, args=(backend, str(qid)))
        for qid in range(4)
        for backend in (first, second)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(sessions) == 2
    assert [len(session.runs) for session in sessions] == [4, 4]
    assert shared.max_active == 1


def test_calibration_data_without_a_bound_reader_reads_nothing():
    assert (
        TergiteEmulatorBackend({"chip_id": "emu", "project_id": "p"}).get_qubit_calibration_data(
            "0"
        )
        == {}
    )


def test_calibration_data_reads_the_bound_reader(store):
    store.data["0"] = {"t1": {"value": 40.0, "unit": "μs"}}
    backend = TergiteEmulatorBackend({"chip_id": "emu"})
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


def _top_level_imports(path: Path) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None:
            modules.add(node.module.split(".")[0])
    return modules


TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "src" / "qdash_tergite_emulator" / "templates"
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
        import qdash_tergite_emulator.plugin
        import qdash_tergite_emulator.manifest
        import qdash_tergite_emulator.backend
        import qdash_tergite_emulator.tasks.params
        import qdash_tergite_emulator.tasks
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
            module == "qdash_tergite_emulator.templates"
            or module.startswith("qdash_tergite_emulator.templates.")
            for module in _all_imports(path)
        )
    ]
    assert not importers


def test_only_the_runtime_imports_tergite():
    src = Path(__file__).resolve().parents[1] / "src" / "qdash_tergite_emulator"
    heavy = {"tergite_tuner", "quantify_scheduler", "xarray", "matplotlib"}
    importers = sorted(
        str(path.relative_to(src)) for path in src.rglob("*.py") if _top_level_imports(path) & heavy
    )
    assert importers == ["backend/runtime.py"]
