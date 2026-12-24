"""The qdash-plugin-sdk conformance kit accepts the ``qubex`` plugin, its backend, and its tasks.

The spec and its manifest import neither the ``qubex`` library nor the backend and task
modules. ``run_plugin_conformance`` checks the spec, its entry point, and its manifest, and
resolves every reference the spec names. It runs no backend factory: each Qubex task measures
through its own ``Experiment`` routine, which the plugin's task tests cover one by one. Here a stand-in ``qubex.Experiment`` drives the backend lifecycle and one
representative task, ``CheckRabi``, through its single and its batch run, without hardware.
"""

from __future__ import annotations

import importlib
import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, cast
from unittest.mock import MagicMock

import numpy as np
import plotly.graph_objects as go
import pytest
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendCapability,
    BaseTask,
    CalibrationNoteCapability,
    ConfigSyncCapability,
    ParameterExportCapability,
    SessionModeCapability,
    WiringCapability,
)
from qdash.plugin_sdk.compatibility import is_sdk_api_compatible
from qdash.plugin_sdk.testing import (
    ConformanceReport,
    assert_backend_conforms,
    assert_backend_thread_safe,
    assert_plugin_entry_point_isolation,
    assert_task_catalog_conforms,
    assert_task_conforms,
    isolated_task_registry,
    run_plugin_conformance,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.manifest import MANIFEST, task_catalog_path
from qdash_qubex.plugin import PLUGIN, REQUIRED_SDK_API_VERSION

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

ENTRY_POINT = "qdash_qubex.plugin:PLUGIN"
TASK_PACKAGE = "qdash_qubex.tasks"
# The hardware libraries, the numerical stack, and every module the worker imports on demand.
FORBIDDEN = (
    "qubex",
    "qubecalib",
    "numpy",
    "scipy",
    "pint",
    "plotly",
    "qdash_qubex.backend",
    "qdash_qubex.tasks",
    "qdash_qubex.templates",
)


def test_plugin_conforms() -> None:
    with isolated_task_registry("qdash_qubex"):
        report = run_plugin_conformance(
            PLUGIN,
            entry_point=ENTRY_POINT,
            extra_forbidden_prefixes=FORBIDDEN,
            check_references=True,
        )

    assert report == ConformanceReport(
        plugin_id="qubex",
        entry_point_checked=True,
        manifests=("qubex",),
        backends=(),
        tasks=(),
    )


def test_spec_declares_one_backend_on_the_published_contract() -> None:
    [backend] = PLUGIN.backends

    assert PLUGIN.sdk_api_version == REQUIRED_SDK_API_VERSION
    assert is_sdk_api_compatible(REQUIRED_SDK_API_VERSION, current=PLUGIN_SDK_API_VERSION)
    assert backend.name == "qubex"
    assert backend.adapter == "qdash_qubex.backend:QubexBackend"
    assert backend.task_modules == (TASK_PACKAGE,)
    assert backend.manifest is MANIFEST
    assert MANIFEST.bundled_task_module == TASK_PACKAGE
    assert MANIFEST.inherits_tasks_from is None


@pytest.mark.parametrize("module", ["qdash_qubex.plugin", "qdash_qubex.manifest"])
def test_spec_and_manifest_modules_import_neither_qubex_nor_the_backend(module: str) -> None:
    # A fresh interpreter, so modules this suite already imported cannot hide an eager import.
    assert_plugin_entry_point_isolation(module, extra_forbidden_prefixes=FORBIDDEN)


def test_flow_templates_are_indexed_for_this_backend() -> None:
    directory = MANIFEST.resolve_flow_templates_dir()
    assert directory is not None
    index = json.loads((directory / "templates.json").read_text(encoding="utf-8"))

    assert index
    assert len({entry["id"] for entry in index}) == len(index)
    for entry in index:
        assert entry["backend"] == "qubex"
        source = (directory / entry["filename"]).read_text(encoding="utf-8")
        assert f"def {entry['function_name']}(" in source


def test_task_catalog_lists_exactly_the_registered_tasks() -> None:
    listed = assert_task_catalog_conforms("qdash_qubex.manifest:task_catalog_path", backend="qubex")
    with isolated_task_registry(TASK_PACKAGE):
        importlib.import_module(TASK_PACKAGE)
        registered = {
            name
            for name, task_cls in BaseTask.registry["qubex"].items()
            if task_cls.__module__.startswith(f"{TASK_PACKAGE}.")
        }

    assert task_catalog_path().is_file()
    assert len(listed) == len(set(listed))
    assert set(listed) == registered


def _label(qid: int) -> str:
    return f"Q{qid:02d}"


class FakeFit(dict[str, float]):
    """Qubex's fit result: the fitted errors by key, and the fit figure."""

    def __init__(self, values: dict[str, float]) -> None:
        super().__init__(values)
        self.figure = go.Figure(go.Scatter(x=[0.0, 1.0], y=[0.0, 1.0]))


@dataclass
class FakeRabiData:
    """One target's Rabi sweep as Qubex returns it, before the fit."""

    target: str
    time_range: np.ndarray = field(default_factory=lambda: np.arange(0.0, 401.0, 8.0))
    data: np.ndarray = field(init=False)
    r2: float = 0.98

    def __post_init__(self) -> None:
        self.data = np.cos(2 * np.pi * 0.0125 * self.time_range) + 0.1j

    def fit(self) -> FakeFit:
        return FakeFit(
            {
                "amplitude_err": 0.001,
                "frequency_err": 0.00001,
                "phase_err": 0.01,
                "offset_err": 0.001,
                "r2": self.r2,
            }
        )


class FakeCalibrationNote:
    """Qubex's calibration note: JSON text that the backend publishes, and a save."""

    def __init__(self) -> None:
        self.saves = 0

    def save(self) -> None:
        self.saves += 1

    @override
    def __str__(self) -> str:
        return json.dumps({"rabi_params": {"Q00": {"r2": 0.98}}})


class FakeExperiment:
    """Stands in for ``qubex.Experiment``: the session and the Rabi measurement CheckRabi uses."""

    instances: ClassVar[list[FakeExperiment]] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.readout_duration = float(kwargs["readout_duration"])
        self.qubit_labels = [_label(qubit) for qubit in kwargs["qubits"]]
        self.params = SimpleNamespace(readout_amplitude={}, control_amplitude={})
        self.ctx = SimpleNamespace(store_rabi_params=self._store_rabi_params)
        self.calib_note = FakeCalibrationNote()
        self.state_centers = {label: {0: -1 + 0j, 1: 1 + 0j} for label in self.qubit_labels}
        self.stored_rabi_params: dict[str, Any] = {}
        self.rabi_calls: list[dict[str, Any]] = []
        self.connected = False
        type(self).instances.append(self)

    def connect(self) -> None:
        self.connected = True

    def disconnect(self) -> None:
        self.connected = False

    def get_qubit_label(self, qubit: int) -> str:
        return _label(qubit)

    def _store_rabi_params(self, params: dict[str, Any]) -> None:
        self.stored_rabi_params.update(params)

    def obtain_rabi_params(self, **kwargs: Any) -> SimpleNamespace:
        self.rabi_calls.append(kwargs)
        targets = kwargs["targets"]
        labels = [targets] if isinstance(targets, str) else list(targets)
        return SimpleNamespace(
            data={label: FakeRabiData(label) for label in labels},
            rabi_params={
                label: SimpleNamespace(
                    amplitude=0.4,
                    frequency=0.0125,
                    phase=0.1,
                    offset=0.0,
                    angle=0.2,
                    noise=0.01,
                    distance=0.9,
                    reference_phase=0.0,
                    r2=0.98,
                )
                for label in labels
            },
        )


class StoredCalibration:
    """The ``CalibrationDataProvider`` QDash binds: what the database holds for each qubit."""

    def __init__(self, data: dict[str, dict[str, dict[str, Any]]]) -> None:
        self.data = data

    def get_qubit_calibration_data(self, qid: str) -> dict[str, dict[str, Any]]:
        return self.data.get(qid, {})

    def get_coupling_calibration_data(self, qid: str) -> dict[str, dict[str, Any]]:
        return self.data.get(qid, {})


@pytest.fixture
def make_backend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[Callable[[], QubexBackend]]:
    """Build Qubex backends whose session is a :class:`FakeExperiment`, without a database."""
    monkeypatch.setattr("qubex.Experiment", FakeExperiment)
    # update_note resolves the qubit label from the chip document.
    monkeypatch.setattr(
        "qdash_qubex.backend.labels.qid_to_label_from_chip", lambda qid, **_kwargs: _label(int(qid))
    )
    config_dir = tmp_path / "config"
    params_dir = tmp_path / "params"
    config_dir.mkdir()
    params_dir.mkdir()

    def factory() -> QubexBackend:
        store = MagicMock()
        store.latest_master_note.return_value = None
        store.create_master_note.return_value = {}
        backend = QubexBackend(
            {
                "task_type": "qubit",
                "qids": ["0"],
                "project_id": "conformance-project",
                "chip_id": "conformance-chip",
                "classifier_dir": str(tmp_path / "classifiers"),
                "config_dir": str(config_dir),
                "params_dir": str(params_dir),
                "note_path": str(tmp_path / "calib_note.json"),
            },
            calibration_note_store=store,
            mux_mapping=MuxMapping.legacy(),
        )
        backend.bind_calibration_data_provider(
            StoredCalibration(
                {
                    "0": {
                        "qubit_frequency": {"value": 7.9, "unit": "GHz"},
                        "resonator_frequency": {"value": 10.2, "unit": "GHz"},
                    }
                }
            )
        )
        return backend

    FakeExperiment.instances.clear()
    yield factory
    FakeExperiment.instances.clear()


def test_backend_conforms_on_a_stand_in_experiment(
    make_backend: Callable[[], QubexBackend],
) -> None:
    backend = make_backend()

    assert_backend_conforms(backend, expected_name="qubex")

    [experiment] = FakeExperiment.instances
    assert experiment.kwargs["qubits"] == [0]
    assert experiment.kwargs["chip_id"] == "conformance-chip"
    assert not experiment.connected
    assert not backend.is_connected
    # The kit saved and published the note through the backend's note capability.
    store = cast("MagicMock", backend.calibration_note_store)
    store.create_master_note.assert_called_once()
    store.merge_master_note.assert_called_once()
    assert store.merge_master_note.call_args.kwargs["note"] == {
        "rabi_params": {"Q00": {"r2": 0.98}}
    }


def test_backend_builds_and_connects_on_worker_threads(
    make_backend: Callable[[], QubexBackend],
) -> None:
    # parallel_by_mux drives one Qubex backend per worker thread.
    assert_backend_thread_safe(make_backend, workers=4, expected_name="qubex")


def test_backend_offers_the_capabilities_its_manifest_relies_on(
    make_backend: Callable[[], QubexBackend],
) -> None:
    backend = make_backend()
    capabilities = backend.get_capabilities()

    assert all(isinstance(capability, BackendCapability) for capability in capabilities)
    for capability_type in (
        WiringCapability,
        SessionModeCapability,
        ConfigSyncCapability,
        ParameterExportCapability,
        CalibrationNoteCapability,
    ):
        assert backend.has_capability(capability_type)
    # Only an instance can write its parameter files and notes.
    for instance_only in (CalibrationNoteCapability, ParameterExportCapability):
        assert not any(isinstance(c, instance_only) for c in type(backend).capabilities)
    assert any(isinstance(c, ConfigSyncCapability) for c in type(backend).capabilities)
    assert backend.supported_task_backends == ("qubex", "qubex_emulator")


def test_check_rabi_conforms_in_single_and_batch_runs(
    make_backend: Callable[[], QubexBackend],
) -> None:
    with isolated_task_registry(TASK_PACKAGE):
        from qdash_qubex.tasks.one_qubit_coarse.check_rabi import CheckRabi

        assert CheckRabi.supports_batch_run()
        backend = make_backend()
        backend.connect()
        try:
            post = assert_task_conforms(CheckRabi, backend=backend, require_raw_data=True)
        finally:
            backend.disconnect()

    assert post is not None
    assert len(post.figures) == 2
    assert post.warnings == []
    assert post.output_parameters["rabi_frequency"].value == pytest.approx(12.5)
    assert post.output_parameters["control_amplitude"].value == pytest.approx(0.0125)
    [experiment] = FakeExperiment.instances
    single, batch = experiment.rabi_calls
    # The control frequency came from the stored qubit frequency, through its fallback.
    assert single["frequencies"] == {"Q00": 7.9}
    assert single["targets"] == "Q00"
    assert batch["targets"] == ["Q00"]
    assert batch["simultaneous"] is True
    assert set(experiment.stored_rabi_params) == {"Q00"}
    assert experiment.calib_note.saves == 2
