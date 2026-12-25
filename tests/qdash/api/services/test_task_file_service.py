import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi import HTTPException

from qdash.api.dependencies import get_task_file_service
from qdash.api.lib.backend_manifest import (
    clear_backend_manifest_cache,
    register_backend_manifest,
)
from qdash.api.lib.task_catalog import discover_tasks, iter_python_files
from qdash.api.services.chip.service import _get_task_names_cached, get_task_names
from qdash.api.services.task_file_service import TaskFileService
from qdash.common.config import plugins as plugins_config
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from qdash.plugin_sdk import BackendCapability, BackendManifest
from tests.qdash.api._fs_swaps import swap_after_listing, swap_dir_for_link

# The inputs the shipped Qubex catalog lists for ``**required_rabi_normalization_inputs()``.
QUBEX_RABI_NORMALIZATION_INPUTS = frozenset(
    {
        "control_amplitude",
        "rabi_amplitude",
        "rabi_phase",
        "rabi_offset",
        "rabi_angle",
        "rabi_noise",
        "rabi_distance",
        "rabi_reference_phase",
        "rabi_r2",
        "maximum_rabi_frequency",
    }
)


def test_uses_calib_tasks_path_from_environment(monkeypatch, tmp_path: Path) -> None:
    calibtasks_dir = tmp_path / "calibtasks"
    (calibtasks_dir / "qubex_emulator").mkdir(parents=True)
    (calibtasks_dir / "qubex").mkdir()
    monkeypatch.setenv("CALIB_TASKS_PATH", str(calibtasks_dir))

    service = TaskFileService()

    assert service._base_path == calibtasks_dir.resolve()
    assert [backend.name for backend in service.list_backends().backends] == [
        "demo_emulator",
        "qubex",
        "qubex_emulator",
    ]


def test_uses_legacy_caltasks_path_from_environment(monkeypatch, tmp_path: Path) -> None:
    calibtasks_dir = tmp_path / "calibtasks"
    calibtasks_dir.mkdir()
    monkeypatch.delenv("CALIB_TASKS_PATH", raising=False)
    monkeypatch.setenv("CALTASKS_PATH", str(calibtasks_dir))

    service = TaskFileService()

    assert service._base_path == calibtasks_dir.resolve()


def test_container_calibtasks_directory_does_not_select_the_sources(
    monkeypatch, tmp_path: Path
) -> None:
    """Without CALIB_TASKS_PATH, the built-in manifest serves even if the sources exist."""
    monkeypatch.delenv("CALIB_TASKS_PATH", raising=False)
    monkeypatch.delenv("CALTASKS_PATH", raising=False)
    calibtasks_dir = tmp_path / "calibtasks"
    calibtasks_dir.mkdir()
    monkeypatch.setattr("qdash.common.config.paths.CALIBTASKS_DIR", calibtasks_dir)

    service = TaskFileService()

    assert service._base_path is None
    assert [backend.name for backend in service.list_backends().backends] == [
        "demo_emulator",
        "qubex",
        "qubex_emulator",
    ]


def test_the_legacy_core_task_path_serves_the_plugin_catalog(monkeypatch) -> None:
    """The 1.11.0 .env.example CALIB_TASKS_PATH no longer hides the plugins' built-in tasks."""
    core = Path(__file__).parents[4] / "src" / "qdash" / "workflow" / "calibtasks"
    monkeypatch.setenv("CALIB_TASKS_PATH", str(core))
    monkeypatch.delenv("CALTASKS_PATH", raising=False)

    service = TaskFileService()

    assert service._base_path is None
    assert [backend.name for backend in service.list_backends().backends] == [
        "demo_emulator",
        "qubex",
        "qubex_emulator",
    ]
    assert service.list_task_info("qubex").tasks


def test_ignores_nonexistent_caltasks_path_from_environment(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CALIB_TASKS_PATH", str(tmp_path / "missing"))
    monkeypatch.delenv("CALTASKS_PATH", raising=False)

    service = TaskFileService()

    assert service._base_path is None


def test_explicit_calibtasks_base_path_takes_precedence(monkeypatch, tmp_path: Path) -> None:
    explicit_dir = tmp_path / "explicit"
    explicit_dir.mkdir()
    monkeypatch.setenv("CALIB_TASKS_PATH", str(tmp_path / "from-env"))

    service = TaskFileService(calibtasks_base_path=explicit_dir)

    assert service._base_path == explicit_dir


def test_get_settings_uses_effective_default_backend_from_environment(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")
    monkeypatch.setenv("CALIB_TASKS_PATH", str(tmp_path))
    clear_plugins_config_cache()

    service = TaskFileService()

    assert service.get_settings().default_backend == "qubex_emulator"


def test_get_task_names_uses_effective_default_backend_and_resolved_calibtasks_path(
    monkeypatch,
    tmp_path: Path,
) -> None:
    calibtasks_dir = tmp_path / "calibtasks"
    fake_dir = calibtasks_dir / "qubex_emulator"
    qubex_dir = calibtasks_dir / "qubex"
    fake_dir.mkdir(parents=True)
    qubex_dir.mkdir()
    (fake_dir / "fake_task.py").write_text(
        'class FakeTask:\n    name: str = "FakeOnlyTask"\n    task_type: str = "qubit"\n',
        encoding="utf-8",
    )
    (qubex_dir / "qubex_task.py").write_text(
        'class QubexTask:\n    name: str = "QubexOnlyTask"\n    task_type: str = "qubit"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("CALIB_TASKS_PATH", str(calibtasks_dir))
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")
    clear_plugins_config_cache()
    get_task_file_service.cache_clear()
    _get_task_names_cached.cache_clear()

    assert get_task_names() == ["FakeOnlyTask"]

    get_task_file_service.cache_clear()
    _get_task_names_cached.cache_clear()


def test_backend_config_reports_db_only_default_backend_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "custom_sim")
    clear_plugins_config_cache()

    assert TaskFileService().get_backend_config().default_backend == "custom_sim"


def test_backend_config_fallback_keeps_default_backend_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_config() -> None:
        raise ValueError("Invalid plugin configuration")

    monkeypatch.setenv("DEFAULT_BACKEND", "custom_sim")
    monkeypatch.setattr("qdash.api.services.task_file_service.load_plugins_config", broken_config)

    response = TaskFileService().get_backend_config()

    assert (response.default_backend, response.backends) == ("custom_sim", {})


def test_backend_config_fallback_is_empty_without_a_default_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_config() -> None:
        raise ValueError("Invalid plugin configuration")

    monkeypatch.delenv("DEFAULT_BACKEND", raising=False)
    monkeypatch.setattr("qdash.api.services.task_file_service.load_plugins_config", broken_config)
    monkeypatch.setattr("qdash.common.config.plugins.load_plugins_config", broken_config)

    response = TaskFileService().get_backend_config()

    assert (response.default_backend, response.backends) == ("", {})


def test_get_task_names_lists_db_only_default_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    requested: list[str] = []

    class _TaskFiles:
        def task_names(self, backend: str) -> list[str]:
            requested.append(backend)
            return ["CustomSimTask"]

    monkeypatch.setenv("DEFAULT_BACKEND", "custom_sim")
    monkeypatch.setattr("qdash.api.services.chip.service.TaskFileService", _TaskFiles)
    _get_task_names_cached.cache_clear()

    try:
        assert (get_task_names(), requested) == (["CustomSimTask"], ["custom_sim"])
    finally:
        _get_task_names_cached.cache_clear()


def test_get_task_names_is_empty_when_default_backend_cannot_be_resolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_default() -> str:
        raise ValueError("Invalid plugin configuration")

    monkeypatch.setattr("qdash.common.config.plugins.get_default_backend", broken_default)
    _get_task_names_cached.cache_clear()

    try:
        assert get_task_names() == []
    finally:
        _get_task_names_cached.cache_clear()


def test_list_task_info_uses_configured_category_and_task_order() -> None:
    clear_plugins_config_cache()

    tasks = TaskFileService().list_task_info("qubex", sort_order="category").tasks
    enabled_tasks = [task for task in tasks if task.enabled]

    assert [task.category for task in enabled_tasks[:3]] == ["One Qubit"] * 3
    assert [task.name for task in enabled_tasks[:5]] == [
        "CheckAdaptiveChevron",
        "CheckChevron",
        "CheckOptimalReadoutAmplitude",
        "CheckOptimalReadoutFrequency",
        "CheckRabi",
    ]
    assert list(dict.fromkeys(task.category for task in enabled_tasks)) == [
        "One Qubit",
        "Two Qubit",
        "CW",
        "Other",
    ]


def test_ef_chevron_is_enabled_with_calibration_and_sweep_metadata() -> None:
    clear_plugins_config_cache()
    tasks = TaskFileService().list_task_info("qubex", enabled_only=True).tasks
    task = next(task for task in tasks if task.name == "CheckAdaptiveEFChevron")

    assert task.enabled
    assert task.category == "One Qubit"
    assert "qubit_frequency" not in task.input_parameters
    assert task.input_parameters["control_frequency"]["resolution"] == "database_required"
    assert task.input_parameters["control_frequency"]["fallback_parameter_names"] == [
        "qubit_frequency"
    ]
    assert not any(name.startswith("drag_pi_") for name in task.input_parameters)
    assert task.input_parameters["hpi_amplitude"]["resolution"] == "database_required"
    assert task.input_parameters["hpi_duration"]["resolution"] == "database_required"
    assert "anharmonicity" not in task.input_parameters
    assert task.input_parameters["control_amplitude"]["resolution"] == "database_required"
    assert task.input_parameters["control_amplitude"]["description"] == (
        "Calibrated GE amplitude used to derive the initial EF drive amplitude"
    )
    assert "ef_control_amplitude" not in task.input_parameters
    assert task.run_parameters["detuning_range"]["value"] == [-0.05, 0.05, 41]
    assert task.run_parameters["shots"]["value"] == 256


def test_cpmg_noise_spectroscopy_is_enabled_in_one_qubit_group() -> None:
    clear_plugins_config_cache()
    task = next(
        task
        for task in TaskFileService().list_task_info("qubex", enabled_only=True).tasks
        if task.name == "CheckCPMGNoiseSpectroscopy"
    )

    assert task.enabled
    assert task.category == "One Qubit"
    assert task.task_type == "qubit"


def test_fh_chevron_is_enabled_with_transition_and_pulse_dependencies() -> None:
    clear_plugins_config_cache()
    tasks = (
        TaskFileService().list_task_info("qubex", sort_order="category", enabled_only=True).tasks
    )
    task = next(task for task in tasks if task.name == "CheckAdaptiveFHChevron")
    task_names = [task.name for task in tasks]

    assert task.enabled
    assert task.category == "One Qubit"
    assert task_names.index("CheckAdaptiveFHChevron") > task_names.index("CreateEFPIPulse")
    assert task.input_parameters["control_frequency_ef"]["fallback_parameter_names"] == [
        "ef_frequency"
    ]
    assert task.input_parameters["control_amplitude"]["description"] == (
        "Calibrated GE amplitude used to derive the initial FH drive amplitude"
    )
    assert task.input_parameters["ef_pi_amplitude"]["resolution"] == "database_required"
    assert task.input_parameters["ef_pi_duration"]["resolution"] == "database_required"
    for name in ("qubit_frequency", "ef_frequency"):
        assert task.input_parameters[name]["resolution"] == "database_optional"
        assert task.input_parameters[name]["user_override"] == "forbidden"
    assert task.run_parameters["detuning_range"]["value"] == [-0.05, 0.05, 41]
    assert task.run_parameters["maximum_harmonic_fit_residual"]["value"] == 0.005
    assert task.run_parameters["shots"]["value"] == 256


def test_fixed_chevrons_are_enabled_with_drive_overrides() -> None:
    clear_plugins_config_cache()
    tasks = (
        TaskFileService().list_task_info("qubex", sort_order="category", enabled_only=True).tasks
    )
    task_names = [task.name for task in tasks]
    assert task_names.index("CheckEFChevron") > task_names.index("CreateHPIPulse")
    assert task_names.index("CheckFHChevron") > task_names.index("CreateEFPIPulse")
    for name in ("CheckEFChevron", "CheckFHChevron"):
        task = next(task for task in tasks if task.name == name)
        assert task.category == "One Qubit"
        assert task.run_parameters["center_frequency"]["value"] is None
        assert task.run_parameters["center_frequency"]["unit"] == "GHz"
        assert task.run_parameters["drive_amplitude"]["value"] is None
        assert task.run_parameters["detuning_range"]["value"] == [-0.05, 0.05, 41]
        assert task.run_parameters["time_range"]["value"] == [0, 257, 8]


def test_ef_configure_is_enabled_with_mode_metadata() -> None:
    clear_plugins_config_cache()
    tasks = TaskFileService().list_task_info("qubex", enabled_only=True).tasks
    task = next(task for task in tasks if task.name == "ConfigureEF")

    assert task.enabled
    assert task.category == "Other"
    assert task.task_type == "qubit"
    assert task.run_parameters["configuration_mode"]["value"] == "ge-ef-cr"
    configure = next(task for task in tasks if task.name == "Configure")
    assert configure.run_parameters["configuration_mode"]["value"] == "ge-cr-cr"


def test_jazz_task_is_enabled_in_two_qubit_group() -> None:
    from qdash.common.config.plugins import is_task_available

    clear_plugins_config_cache()
    task = next(
        task
        for task in TaskFileService().list_task_info("qubex", enabled_only=True).tasks
        if task.name == "CheckJAZZ"
    )

    assert task.enabled
    assert task.category == "Two Qubit"
    assert task.task_type == "coupling"
    assert is_task_available("CheckJAZZ", "qubex")


def test_coupling_strength_exposes_optional_database_anharmonicities() -> None:
    clear_plugins_config_cache()
    task = next(
        task
        for task in TaskFileService().list_task_info("qubex", enabled_only=True).tasks
        if task.name == "CheckCouplingStrength"
    )

    assert task.category == "Two Qubit"
    for name in ("control_qubit_anharmonicity", "target_qubit_anharmonicity"):
        parameter = task.input_parameters[name]
        assert parameter["resolution"] == "database_optional"
        assert parameter["user_override"] == "forbidden"
        assert parameter["default_value"] is None
        assert parameter["parameter_name"] == "qubit_anharmonicity"
        assert parameter["parameter_aliases"] == ["anharmonicity"]


def test_list_task_info_extracts_input_parameter_metadata() -> None:
    clear_plugins_config_cache()
    service = TaskFileService()

    tasks = service.list_task_info("qubex").tasks
    task = next(t for t in tasks if t.name == "CheckRabi")

    parameter = task.input_parameters["control_frequency"]
    assert parameter["resolution"] == "database_required"
    assert parameter["fallback_parameter_names"] == ["qubit_frequency"]


def test_emulator_backend_publishes_the_qubex_task_declarations() -> None:
    """A qubex task routed to the Qubex emulator backend keeps its qubex declaration in the catalog."""
    clear_plugins_config_cache()
    service = TaskFileService()

    fake = {t.name: t for t in service.list_task_info("qubex_emulator").tasks}
    qubex = {t.name: t for t in service.list_task_info("qubex").tasks}

    assert fake["CheckRabi"].input_parameters == qubex["CheckRabi"].input_parameters
    assert fake["CheckRabi"].run_parameters == qubex["CheckRabi"].run_parameters
    assert fake["QubexEmulatorBringUp"].input_parameters == {}
    assert "QubexEmulatorBringUp" not in qubex


def test_coarse_readout_task_is_enabled_with_resolvable_input_metadata() -> None:
    clear_plugins_config_cache()
    task = next(
        task
        for task in TaskFileService().list_task_info("qubex", enabled_only=True).tasks
        if task.name == "CheckCoarseReadoutParams"
    )

    assert task.enabled
    assert set(task.input_parameters) == {
        "control_frequency",
        "control_amplitude",
        "readout_frequency",
        "readout_amplitude",
    }
    assert task.run_parameters["readout_duration"]["value"] == 1024
    assert task.run_parameters["readout_duration"]["unit"] == "ns"


def test_list_task_info_resolves_local_and_qubex_constants() -> None:
    from qubex.experiment.experiment_constants import CALIBRATION_SHOTS

    clear_plugins_config_cache()
    task = next(
        task for task in TaskFileService().list_task_info("qubex").tasks if task.name == "CheckRabi"
    )

    assert task.input_parameters["control_amplitude"]["default_value"] == 0.0125
    assert task.run_parameters["readout_duration"]["value"] == 1024
    assert task.run_parameters["shots"]["value"] == CALIBRATION_SHOTS
    assert task.run_parameters["interval"]["value"] == 150 * 1024

    check_t1 = next(
        task for task in TaskFileService().list_task_info("qubex").tasks if task.name == "CheckT1"
    )
    assert check_t1.input_parameters["rabi_amplitude"] == {
        "resolution": "database_required",
        "user_override": "allowed",
        "default_value": None,
        "parameter_name": "rabi_amplitude",
        "qid_role": "self",
        "unit": "a.u.",
        "ui_group": "Rabi normalization",
        "ui_group_collapsed": True,
    }
    assert check_t1.run_parameters["time_range"]["value"] == [
        2.0,
        pytest.approx(5.698970004336019),
        51,
    ]


def test_list_task_info_prefers_generated_catalog(tmp_path: Path) -> None:
    backend_dir = tmp_path / "qubex"
    backend_dir.mkdir()
    (backend_dir / "ignored.py").write_text(
        'class Ignored:\n    name = "FromAst"\n', encoding="utf-8"
    )
    (tmp_path / "task_catalog.json").write_text(
        json.dumps(
            {
                "version": 1,
                "backends": {
                    "qubex": [
                        {
                            "name": "FromCatalog",
                            "class_name": "CatalogTask",
                            "task_type": "qubit",
                            "file_path": "catalog_task.py",
                            "input_parameters": {"readout_duration": {"default_value": 384.0}},
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )

    task = TaskFileService(calibtasks_base_path=tmp_path).list_task_info("qubex").tasks[0]

    assert task.name == "FromCatalog"
    assert task.input_parameters["readout_duration"]["default_value"] == 384.0


@pytest.mark.parametrize(
    "catalog_text",
    [
        "{not json",
        json.dumps([]),
        json.dumps({"version": 2, "backends": {"qubex": []}}),
        json.dumps({"version": 1}),
        json.dumps({"version": 1, "backends": {"qubex_emulator": []}}),
        json.dumps({"version": 1, "backends": {"qubex": [{"name": "MissingFields"}]}}),
    ],
    ids=["invalid-json", "not-object", "other-version", "no-backends", "no-backend", "invalid"],
)
def test_list_task_info_falls_back_to_sources_when_catalog_cannot_serve_backend(
    tmp_path: Path, catalog_text: str
) -> None:
    backend_dir = tmp_path / "qubex"
    backend_dir.mkdir()
    (backend_dir / "task.py").write_text('class Task:\n    name = "FromAst"\n', encoding="utf-8")
    (tmp_path / "task_catalog.json").write_text(catalog_text, encoding="utf-8")

    tasks = TaskFileService(calibtasks_base_path=tmp_path).list_task_info("qubex").tasks

    assert [(task.name, task.file_path) for task in tasks] == [("FromAst", "task.py")]


@dataclass(frozen=True)
class _LabParameterHelpers(BackendCapability):
    def task_catalog_parameter_defaults(self, helper: str) -> dict[str, object] | None:
        return {"unit": "ns", "default_value": 256} if helper == "lab_duration" else None

    def expand_task_catalog_parameters(
        self, helper: str, options: Mapping[str, object]
    ) -> dict[str, dict[str, object]] | None:
        if helper != "lab_inputs" or options:
            return None
        return {"lab_amplitude": {"resolution": "database_required", "unit": "a.u."}}


def test_list_task_info_reads_plugin_helper_calls_in_task_sources(tmp_path: Path) -> None:
    backend_dir = tmp_path / "lab_hw"
    backend_dir.mkdir()
    (backend_dir / "task.py").write_text(
        "class LabTask:\n"
        '    name = "LabTask"\n'
        "    input_parameters = {**lab_inputs()}\n"
        '    run_parameters = {"duration": lab_duration()}\n',
        encoding="utf-8",
    )
    register_backend_manifest(
        BackendManifest(name="lab_hw", capabilities=(_LabParameterHelpers(),))
    )
    try:
        [task] = TaskFileService(calibtasks_base_path=tmp_path).list_task_info("lab_hw").tasks
    finally:
        clear_backend_manifest_cache()

    assert task.input_parameters == {
        "lab_amplitude": {"resolution": "database_required", "unit": "a.u."}
    }
    assert task.run_parameters == {"duration": {"unit": "ns", "value": 256}}


def test_list_task_info_includes_database_input_parameter_dependencies() -> None:
    clear_plugins_config_cache()
    service = TaskFileService()

    tasks = service.list_task_info("qubex").tasks
    task = next(t for t in tasks if t.name == "CheckT2EchoAverage")

    assert (
        set(task.input_parameters)
        == {
            "control_frequency",
            "hpi_amplitude",
            "hpi_duration",
            "pi_amplitude",
            "pi_duration",
            "readout_amplitude",
            "readout_frequency",
        }
        | QUBEX_RABI_NORMALIZATION_INPUTS
    )
    assert task.input_parameters["control_frequency"] == {
        "resolution": "database_required",
        "user_override": "allowed",
        "default_value": None,
        "unit": "GHz",
        "description": "Calibrated GE control frequency",
        "fallback_parameter_names": ["qubit_frequency"],
    }
    assert task.input_parameters["readout_frequency"]["fallback_parameter_names"] == [
        "resonator_frequency"
    ]
    assert task.input_parameters["pi_duration"]["parameter_aliases"] == ["pi_length"]
    assert task.run_parameters["readout_duration"]["unit"] == "ns"
    assert task.run_parameters["readout_duration"]["value"] == 1024


def test_list_task_info_extracts_output_parameter_names() -> None:
    clear_plugins_config_cache()
    service = TaskFileService()

    tasks = {t.name: t for t in service.list_task_info("qubex").tasks}

    assert "rabi_amplitude" in tasks["CheckRabi"].output_parameters
    assert tasks["CreateHPIPulse"].output_parameters[:1] == ["hpi_amplitude"]


def test_cross_resonance_catalog_groups_control_and_target_rabi_inputs() -> None:
    task = next(
        task
        for task in TaskFileService().list_task_info("qubex").tasks
        if task.name == "CheckCrossResonance"
    )
    rabi_input_names = {
        f"{prefix}{name}"
        for prefix in ("control_", "target_")
        for name in QUBEX_RABI_NORMALIZATION_INPUTS
    }

    assert rabi_input_names <= set(task.input_parameters)
    assert {task.input_parameters[name]["ui_group"] for name in rabi_input_names} == {
        "Rabi normalization"
    }
    assert all(
        task.input_parameters[name]["ui_group_collapsed"] is True for name in rabi_input_names
    )


DOCUMENTED_TASK_SOURCE = '''
from typing import ClassVar

from qdash.plugin_sdk import TaskDocumentation


class DocumentedTask:
    """Legacy docstring that documentation replaces."""

    name: str = "DocumentedTask"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description="Measures something specific.",
        when_to_use="Run it after the qubit frequency is known.",
        prerequisites=("qubit_frequency is stored.", "A calibrated readout."),
    )


class LegacyTask:
    """Docstring-only task description."""

    name = "LegacyTask"
    task_type = "qubit"
'''


def _write_backend(tmp_path: Path, source: str) -> TaskFileService:
    backend_dir = tmp_path / "qubex"
    backend_dir.mkdir()
    (backend_dir / "tasks.py").write_text(source, encoding="utf-8")
    return TaskFileService(calibtasks_base_path=tmp_path)


def test_declared_documentation_takes_precedence_over_docstring(tmp_path: Path) -> None:
    service = _write_backend(tmp_path, DOCUMENTED_TASK_SOURCE)

    tasks = {task.name: task for task in service.list_task_info("qubex").tasks}

    documented = tasks["DocumentedTask"]
    assert documented.description == "Measures something specific."
    assert documented.documentation is not None
    assert documented.documentation.when_to_use == "Run it after the qubit frequency is known."
    assert documented.documentation.prerequisites == (
        "qubit_frequency is stored.",
        "A calibrated readout.",
    )
    assert service.documentation_errors == []


def test_undocumented_task_falls_back_to_docstring(tmp_path: Path) -> None:
    service = _write_backend(tmp_path, DOCUMENTED_TASK_SOURCE)

    legacy = {task.name: task for task in service.list_task_info("qubex").tasks}["LegacyTask"]

    assert legacy.description == "Docstring-only task description."
    assert legacy.documentation is None


@pytest.mark.parametrize(
    ("declaration", "reason"),
    [
        ("DOCS", "literal TaskDocumentation(...) call"),
        ('build_docs(description="x")', "literal TaskDocumentation(...) call"),
        ('TaskDocumentation("positional")', "keyword arguments"),
        ("TaskDocumentation(**DOCS)", "** arguments"),
        ('TaskDocumentation(description=f"{NAME} task")', "must be a string literal"),
        ("TaskDocumentation(description=explode())", "must be a string literal"),
        ('TaskDocumentation(description="")', "description"),
        ('TaskDocumentation(description="x", prerequisites=[1])', "prerequisites.0"),
        ('TaskDocumentation(description="x", next_actions=["y"])', "next_actions"),
        ('TaskDocumentation(description="x", references=["y"])', "references"),
    ],
)
def test_unsupported_documentation_is_rejected_without_executing_the_module(
    tmp_path: Path, declaration: str, reason: str
) -> None:
    source = f'''
raise RuntimeError("task modules must not be imported for metadata")


class BrokenTask:
    """Docstring fallback."""

    name = "BrokenTask"
    documentation = {declaration}
'''
    service = _write_backend(tmp_path, source)

    task = service.list_task_info("qubex").tasks[0]

    assert task.description == "Docstring fallback."
    assert task.documentation is None
    assert len(service.documentation_errors) == 1
    assert service.documentation_errors[0].startswith("tasks.py:BrokenTask: ")
    assert reason in service.documentation_errors[0]


def test_explicit_none_documentation_is_treated_as_undocumented(tmp_path: Path) -> None:
    service = _write_backend(
        tmp_path,
        'class Task:\n    """Doc."""\n\n    name = "Task"\n    documentation = None\n',
    )

    task = service.list_task_info("qubex").tasks[0]

    assert task.description == "Doc."
    assert task.documentation is None
    assert service.documentation_errors == []


def test_catalog_publishes_the_same_documentation_for_fake_and_qubex_tasks() -> None:
    """The Qubex emulator backend runs qubex classes, so it publishes their documentation unchanged."""
    clear_plugins_config_cache()
    qubex = {t.name: t for t in TaskFileService().list_task_info("qubex").tasks}
    fake = {t.name: t for t in TaskFileService().list_task_info("qubex_emulator").tasks}
    for name, task in fake.items():
        if name in qubex:
            assert task.documentation == qubex[name].documentation, name
    for name in ("CheckChevron", "CheckRabi", "CheckRamsey", "CheckT1"):
        documentation = fake[name].documentation
        assert documentation is not None, name
        assert fake[name].description == documentation.description


# --- Backend path confinement ---

_TASK_SOURCE = 'class {cls}:\n    name: str = "{name}"\n'


def _write_task(path: Path, name: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_TASK_SOURCE.format(cls=name, name=name), encoding="utf-8")


@pytest.fixture
def calibtasks(tmp_path: Path) -> Path:
    base = tmp_path / "calibtasks"
    _write_task(base / "qubex_emulator" / "one_qubit" / "rabi.py", "FakeRabi")
    _write_task(base / "fakeextra" / "secret.py", "SiblingTask")
    _write_task(tmp_path / "outside" / "outside.py", "OutsideTask")
    return base


@pytest.mark.parametrize(
    "backend",
    ["../outside", "..", ".", "", "fake/one_qubit", "fake/../fake", ".hidden", "__pycache__"],
)
def test_list_task_info_rejects_backend_that_is_not_a_single_name(
    calibtasks: Path, backend: str
) -> None:
    with pytest.raises(HTTPException) as exc_info:
        TaskFileService(calibtasks).list_task_info(backend)

    assert exc_info.value.status_code == 400


def test_list_task_info_rejects_absolute_backend(calibtasks: Path) -> None:
    with pytest.raises(HTTPException) as exc_info:
        TaskFileService(calibtasks).list_task_info(str(calibtasks.parent / "outside"))

    assert exc_info.value.status_code == 400


def test_list_task_info_rejects_backend_link_outside_base(calibtasks: Path) -> None:
    (calibtasks / "escape").symlink_to(calibtasks.parent / "outside", target_is_directory=True)

    with pytest.raises(HTTPException) as exc_info:
        TaskFileService(calibtasks).list_task_info("escape")

    assert exc_info.value.status_code == 400


def test_list_task_info_reports_missing_backend(calibtasks: Path) -> None:
    with pytest.raises(HTTPException) as exc_info:
        TaskFileService(calibtasks).list_task_info("missing")

    assert exc_info.value.status_code == 404


def test_list_task_info_reads_only_the_named_backend(calibtasks: Path) -> None:
    """A sibling sharing the name as a prefix ("fakeextra") is not part of "qubex_emulator"."""
    tasks = TaskFileService(calibtasks).list_task_info("qubex_emulator").tasks

    assert [(task.name, task.file_path) for task in tasks] == [("FakeRabi", "one_qubit/rabi.py")]


def test_list_task_info_accepts_discovered_backend_without_config(calibtasks: Path) -> None:
    clear_plugins_config_cache()
    service = TaskFileService(calibtasks)

    assert "fakeextra" in [backend.name for backend in service.list_backends().backends]
    tasks = service.list_task_info("fakeextra").tasks

    assert [task.name for task in tasks] == ["SiblingTask"]
    assert tasks[0].enabled is False


def test_list_task_info_does_not_follow_links_out_of_backend(calibtasks: Path) -> None:
    backend = calibtasks / "qubex_emulator"
    outside = calibtasks.parent / "outside"
    (backend / "linked_dir").symlink_to(outside, target_is_directory=True)
    (backend / "linked_file.py").symlink_to(outside / "outside.py")
    (backend / "one_qubit" / "loop").symlink_to(backend, target_is_directory=True)
    (backend / "sibling.py").symlink_to(calibtasks / "fakeextra" / "secret.py")

    tasks = TaskFileService(calibtasks).list_task_info("qubex_emulator").tasks

    assert [task.name for task in tasks] == ["FakeRabi"]


def test_list_task_info_keeps_file_links_inside_backend(calibtasks: Path) -> None:
    backend = calibtasks / "qubex_emulator"
    (backend / "alias.py").symlink_to(backend / "one_qubit" / "rabi.py")

    tasks = (
        TaskFileService(calibtasks).list_task_info("qubex_emulator", sort_order="file_path").tasks
    )

    assert [task.file_path for task in tasks] == ["alias.py", "one_qubit/rabi.py"]


def test_list_task_info_skips_link_cycles(calibtasks: Path) -> None:
    backend = calibtasks / "qubex_emulator"
    (backend / "alias.py").symlink_to(backend / "one_qubit" / "rabi.py")
    (backend / "self.py").symlink_to("self.py")
    (backend / "ping.py").symlink_to("pong.py")
    (backend / "pong.py").symlink_to("ping.py")
    (backend / "one_qubit" / "loop").symlink_to("loop")

    tasks = (
        TaskFileService(calibtasks).list_task_info("qubex_emulator", sort_order="file_path").tasks
    )

    assert [(task.name, task.file_path) for task in tasks] == [
        ("FakeRabi", "alias.py"),
        ("FakeRabi", "one_qubit/rabi.py"),
    ]


@pytest.fixture
def swap_backend(calibtasks: Path) -> tuple[Path, Path]:
    """A backend with sibling directories and an outside directory with the same layout."""
    backend = calibtasks / "qubex_emulator"
    for name in ("a", "b", "c"):
        _write_task(backend / name / "task.py", f"Inside{name.upper()}")
    outside = calibtasks.parent / "outside"
    _write_task(outside / "task.py", "OutsideTask")
    return backend, outside


def test_list_task_info_refuses_backend_replaced_after_validation(
    calibtasks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = TaskFileService(calibtasks)
    resolve = service._resolve_source_backend_path

    def resolve_then_swap(base_path: Path, backend: str) -> Path:
        checked = resolve(base_path, backend)
        checked.rename(calibtasks / "original")
        checked.symlink_to(calibtasks.parent / "outside", target_is_directory=True)
        return checked

    monkeypatch.setattr(service, "_resolve_source_backend_path", resolve_then_swap)

    assert service.list_task_info("qubex_emulator").tasks == []


def test_task_discovery_refuses_directory_swapped_for_link_before_descent(
    swap_backend: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    backend, outside = swap_backend
    # "b" is listed as a directory, then swapped for a link while a sibling is read.
    swapped = swap_after_listing(
        monkeypatch, [backend / "a", backend / "c"], swap_dir_for_link(backend / "b", outside)
    )

    tasks = discover_tasks(backend.parent, backend).tasks

    assert swapped == [True]
    names = {task.name for task in tasks}
    assert "OutsideTask" not in names
    assert {"FakeRabi", "InsideA", "InsideC"} <= names


def test_task_discovery_parses_files_from_the_listed_directory(
    swap_backend: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    backend, outside = swap_backend
    # "b" is swapped for a link after its own entries were listed, before they are parsed.
    swapped = swap_after_listing(
        monkeypatch, [backend / "b"], swap_dir_for_link(backend / "b", outside)
    )

    tasks = discover_tasks(backend.parent, backend).tasks

    assert swapped == [True]
    assert [(task.name, task.file_path) for task in tasks] == [
        ("InsideA", "a/task.py"),
        ("InsideB", "b/task.py"),
        ("InsideC", "c/task.py"),
        ("FakeRabi", "one_qubit/rabi.py"),
    ]


def test_task_discovery_closes_descriptors_when_stopped_early(
    swap_backend: tuple[Path, Path],
) -> None:
    backend, _ = swap_backend
    baseline = len(list(Path("/dev/fd").iterdir()))

    files = iter_python_files(backend.parent, backend)
    assert next(files).parts == ("a", "task.py")
    files.close()

    assert len(list(Path("/dev/fd").iterdir())) == baseline


def test_get_backend_config_accepts_adapter_without_exposing_it(
    monkeypatch, tmp_path: Path
) -> None:
    config_dir = tmp_path / "config"
    (config_dir / "app").mkdir(parents=True)
    (config_dir / "app" / "plugins.yaml").write_text(
        "default_backend: qubex\n"
        "backends:\n"
        "  qubex:\n    description: hw\n    tasks:\n      One Qubit: [CheckRabi]\n"
        "  my_backend:\n    description: lab\n    adapter: my_lab.backend:MyBackend\n"
        "    tasks:\n      One Qubit: [CheckT1]\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(plugins_config, "_plugin_backend_names", list)
    monkeypatch.delenv("DEFAULT_BACKEND", raising=False)
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()
    try:
        response = TaskFileService(calibtasks_base_path=tmp_path).get_backend_config()
    finally:
        ConfigLoader.clear_cache()
        clear_plugins_config_cache()

    assert response.model_dump()["backends"] == {
        "qubex": {"description": "hw", "tasks": ["CheckRabi"]},
        "my_backend": {"description": "lab", "tasks": ["CheckT1"]},
    }


# --- Opt-out task exposure ---

_TYPED_TASK_SOURCE = 'class {name}:\n    name: str = "{name}"\n    task_type: str = "{task_type}"\n'


@pytest.fixture
def lab_backend(monkeypatch, tmp_path: Path):
    """A ``my_lab`` backend with three tasks, provided by a plugin, and a qubex entry."""
    base = tmp_path / "calibtasks"
    for name, task_type in (("LabRabi", "qubit"), ("LabT1", "qubit"), ("LabZZ", "coupling")):
        path = base / "my_lab" / f"{name.lower()}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_TYPED_TASK_SOURCE.format(name=name, task_type=task_type), "utf-8")
    config_dir = tmp_path / "config"
    (config_dir / "app").mkdir(parents=True)
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(plugins_config, "_plugin_backend_names", lambda: ["my_lab"])
    monkeypatch.delenv("DEFAULT_BACKEND", raising=False)

    def write(content: str) -> TaskFileService:
        (config_dir / "app" / "plugins.yaml").write_text(content, encoding="utf-8")
        ConfigLoader.clear_cache()
        clear_plugins_config_cache()
        return TaskFileService(calibtasks_base_path=base, extra_paths=[])

    yield write
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()


def _enabled(service: TaskFileService, backend: str) -> dict[str, str | None]:
    tasks = service.list_task_info(backend, enabled_only=True).tasks
    return {task.name: task.category for task in tasks}


def test_plugin_backend_without_a_plugins_yaml_entry_exposes_every_task(lab_backend) -> None:
    service = lab_backend("default_backend: qubex\nbackends:\n  qubex:\n    tasks: {}\n")

    assert _enabled(service, "my_lab") == {
        "LabRabi": "qubit",
        "LabT1": "qubit",
        "LabZZ": "coupling",
    }
    assert sorted(service.enabled_task_names("my_lab")) == ["LabRabi", "LabT1", "LabZZ"]
    config = service.get_backend_config().model_dump()
    assert config["backends"]["my_lab"]["description"] == ""
    assert sorted(config["backends"]["my_lab"]["tasks"]) == ["LabRabi", "LabT1", "LabZZ"]


def test_disabled_tasks_hide_auto_exposed_tasks(lab_backend) -> None:
    service = lab_backend(
        "default_backend: my_lab\nbackends:\n  my_lab:\n    disabled_tasks: [LabT1]\n"
    )

    assert _enabled(service, "my_lab") == {"LabRabi": "qubit", "LabZZ": "coupling"}
    hidden = next(t for t in service.list_task_info("my_lab").tasks if t.name == "LabT1")
    assert not hidden.enabled
    assert hidden.category is None
    config = service.get_backend_config().model_dump()
    assert config["categories"] == {"coupling": ["LabZZ"], "qubit": ["LabRabi"]}
    ordered = service.list_task_info("my_lab", sort_order="category", enabled_only=True).tasks
    assert [task.name for task in ordered] == ["LabZZ", "LabRabi"]


def test_explicit_task_list_still_limits_the_backend(lab_backend) -> None:
    service = lab_backend(
        "backends:\n  my_lab:\n    tasks:\n      Lab: [LabT1, LabRabi]\n"
        "    disabled_tasks: [LabRabi]\n"
    )

    assert _enabled(service, "my_lab") == {"LabT1": "Lab"}
    assert service.enabled_task_names("my_lab") == ["LabT1"]


def test_catalog_run_resolves_an_auto_exposed_task(lab_backend) -> None:
    from qdash.api.services.catalog_task_run import resolve_catalog_task

    service = lab_backend("backends:\n  my_lab:\n    disabled_tasks: [LabT1]\n")

    task, backend = resolve_catalog_task(service, "LabRabi", "my_lab")
    assert (task.name, backend) == ("LabRabi", "my_lab")
    with pytest.raises(HTTPException, match="not enabled"):
        resolve_catalog_task(service, "LabT1", "my_lab")
    with pytest.raises(HTTPException, match="not available"):
        resolve_catalog_task(service, "Missing", "my_lab")


def test_cached_task_list_follows_plugins_yaml_changes(lab_backend) -> None:
    service = lab_backend("backends:\n  my_lab: {}\n")
    assert set(_enabled(service, "my_lab")) == {"LabRabi", "LabT1", "LabZZ"}

    # The task sources are unchanged, so only the exposure settings can invalidate the cache.
    lab_backend("backends:\n  my_lab:\n    disabled_tasks: [LabRabi]\n")
    assert set(_enabled(service, "my_lab")) == {"LabT1", "LabZZ"}
    assert sorted(service.enabled_task_names("my_lab")) == ["LabT1", "LabZZ"]

    lab_backend("backends:\n  my_lab:\n    tasks:\n      Lab: [LabZZ]\n")
    assert _enabled(service, "my_lab") == {"LabZZ": "Lab"}


def test_cached_task_order_follows_reordered_categories(lab_backend) -> None:
    service = lab_backend(
        "backends:\n  my_lab:\n    tasks:\n      cat_a: [LabRabi]\n      cat_b: [LabT1]\n"
    )

    def ordered() -> list[str]:
        tasks = service.list_task_info("my_lab", sort_order="category", enabled_only=True).tasks
        return [task.name for task in tasks]

    assert ordered() == ["LabRabi", "LabT1"]

    lab_backend("backends:\n  my_lab:\n    tasks:\n      cat_b: [LabT1]\n      cat_a: [LabRabi]\n")
    assert ordered() == ["LabT1", "LabRabi"]
