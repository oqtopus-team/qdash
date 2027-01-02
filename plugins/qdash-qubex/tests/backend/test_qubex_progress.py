"""Tests for forwarding qubex tqdm progress into QDash."""

from __future__ import annotations

import importlib
from io import StringIO
from typing import TYPE_CHECKING, cast

import pytest

from qdash.plugin_sdk import ProgressPlan
from qdash_qubex.backend.progress import (
    ReportingTqdm,
    capture_qubex_progress,
)

if TYPE_CHECKING:
    from types import ModuleType

    from qdash.plugin_sdk import TaskProgress


def _service_tqdm(service: ModuleType) -> type[ReportingTqdm]:
    """Read the dynamically patched internal attribute, not a public qubex export."""
    return cast("type[ReportingTqdm]", service.tqdm)


def test_capture_qubex_progress_reports_completion() -> None:
    """The patched qubex tqdm should emit a final snapshot with zero ETA."""
    from qubex.experiment.services import characterization_service

    events: list[TaskProgress] = []

    with capture_qubex_progress(events.append):
        for _ in _service_tqdm(characterization_service)(
            range(3),
            desc="control power sweep for Q00",
            file=StringIO(),
        ):
            pass

    assert events
    assert events[-1].current == 3
    assert events[-1].total == 3
    assert events[-1].description == "control power sweep for Q00"
    assert events[-1].eta_seconds == 0.0
    assert events[-1].updated_at
    assert events[-1].phase == 1
    assert events[-1].has_multiple_phases is False


@pytest.mark.parametrize(
    "task_name",
    [
        "CheckAdaptiveChevron",
        "CheckChevron",
        "CheckCrossResonance",
        "CheckRamsey",
        "CheckT1Average",
        "CheckT2EchoAverage",
        "CreateDRAGHPIPulse",
        "CreateDRAGPIPulse",
        "CreateZX90",
    ],
)
def test_known_multi_phase_tasks_announce_sequential_sweeps(task_name: str) -> None:
    """Known multi-phase tasks should warn before their first progress reset."""
    from qubex.experiment.services import measurement_service

    events: list[TaskProgress] = []
    with capture_qubex_progress(events.append, task_name=task_name):
        list(_service_tqdm(measurement_service)(range(2), disable=True, file=StringIO()))
        list(_service_tqdm(measurement_service)(range(3), disable=True, file=StringIO()))

    assert events[0].phase == 1
    assert events[0].has_multiple_phases is True
    assert events[-1].phase == 2
    assert events[-1].has_multiple_phases is True


def test_capture_qubex_progress_includes_phase_count_bounds() -> None:
    """Progress snapshots should carry the task's complete phase plan."""
    from qubex.experiment.services import measurement_service

    events: list[TaskProgress] = []
    with capture_qubex_progress(
        events.append,
        task_name="CheckAdaptiveChevron",
        plan=ProgressPlan(minimum_phases=2, maximum_phases=4),
    ):
        list(_service_tqdm(measurement_service)(range(2), disable=True, file=StringIO()))

    assert events[-1].phase_total_min == 2
    assert events[-1].phase_total_max == 4
    assert events[-1].overall_eta_seconds is None


def test_adaptive_ramsey_batch_progress_has_no_single_qubit_phase_limit() -> None:
    """Progress keeps advancing across both sweeps of each batch qubit."""
    from qubex.experiment.services import measurement_service

    from qdash.workflow.execution.progress import resolve_progress_plan
    from qdash_qubex.tasks import CheckAdaptiveRamsey

    task = CheckAdaptiveRamsey()
    events: list[TaskProgress] = []
    with capture_qubex_progress(
        events.append, task_name=task.name, plan=resolve_progress_plan(task)
    ):
        for _ in range(4):
            list(_service_tqdm(measurement_service)(range(2), disable=True, file=StringIO()))

    assert events[0].has_multiple_phases is True
    assert events[-1].phase == 4
    assert all(event.phase_total_max is None for event in events)


def test_overall_eta_uses_elapsed_time_across_sweeps_and_resets_per_task(monkeypatch) -> None:
    """Whole-search ETA survives phase boundaries and includes time between sweeps."""
    clock = [100.0]
    monkeypatch.setattr("qdash_qubex.backend.progress.time.monotonic", lambda: clock[0])
    events: list[TaskProgress] = []
    with capture_qubex_progress(events.append, plan=ProgressPlan(3, 3)):
        with ReportingTqdm(total=2, disable=True, file=StringIO()) as bar:
            assert events[-1].overall_eta_seconds is None
            clock[0] = 102
            bar.update()
            bar.display()
            assert events[-1].overall_eta_seconds is None
            clock[0] = 104
            bar.update()
            bar.display()
            assert events[-1].overall_eta_seconds == pytest.approx(8)
        clock[0] = 106
        with ReportingTqdm(total=2, disable=True, file=StringIO()) as bar:
            assert events[-1].current == 0
            assert events[-1].overall_eta_seconds == pytest.approx(12)
            clock[0] = 108
            bar.update()
            bar.display()
            assert events[-1].overall_eta_seconds == pytest.approx(8)
            clock[0] = 110
            bar.update()
            bar.display()
            assert events[-1].overall_eta_seconds == pytest.approx(5)
        clock[0] = 112
        with ReportingTqdm(total=2, disable=True, file=StringIO()) as bar:
            assert events[-1].overall_eta_seconds == pytest.approx(6)
            clock[0] = 116
            bar.update(2)
            bar.display()
            assert events[-1].overall_eta_seconds == 0

    clock[0] = 200
    with (
        capture_qubex_progress(events.append, plan=ProgressPlan(2, 2)),
        ReportingTqdm(total=2, disable=True, file=StringIO()) as bar,
    ):
        assert events[-1].phase == 1
        assert events[-1].overall_eta_seconds is None
        clock[0] = 204
        bar.update(2)
        bar.display()
        assert events[-1].overall_eta_seconds == pytest.approx(4)


def test_capture_qubex_progress_reports_before_first_iteration() -> None:
    """A long-running first sweep point should still show initial progress."""
    from qubex.experiment.services import characterization_service

    events: list[TaskProgress] = []
    with capture_qubex_progress(events.append, task_name="CheckQubitSpectroscopy"):
        progress = _service_tqdm(characterization_service)(
            range(3),
            desc="control power sweep for Q00",
            file=StringIO(),
        )
        assert events[-1].current == 0
        assert events[-1].total == 3
        progress.close()


def test_capture_qubex_progress_patches_measurement_service() -> None:
    """Measurement-service experiments should use the same progress adapter."""
    from qubex.experiment.services import measurement_service

    events: list[TaskProgress] = []
    with capture_qubex_progress(events.append):
        list(
            _service_tqdm(measurement_service)(
                range(2),
                desc="Sweeping parameters",
                disable=True,
                file=StringIO(),
            )
        )

    assert events[-1].current == 2
    assert events[-1].description == "Sweeping parameters"


def test_capture_qubex_progress_patches_filtered_ckp() -> None:
    """Contrib experiments should forward their own tqdm loops as well."""
    from qubex.contrib.experiment import ckp_characterization

    events: list[TaskProgress] = []
    with capture_qubex_progress(events.append, task_name="CheckCKP"):
        list(_service_tqdm(ckp_characterization)(range(2), file=StringIO()))

    assert events[0].current == 0
    assert events[-1].current == 2
    assert events[-1].total == 2
    assert {event.description for event in events} == {"Filtered CKP sweep"}
    assert events[-1].has_multiple_phases is True


def test_capture_qubex_progress_patches_quantum_efficiency() -> None:
    """Quantum efficiency's combined sweep should be visible in QDash."""
    module = importlib.import_module("qubex.contrib.experiment.quantum_efficiency_measurement")
    events: list[TaskProgress] = []
    with capture_qubex_progress(events.append, task_name="CheckQuantumEfficiency"):
        progress = _service_tqdm(module)(
            total=4,
            desc="Quantum efficiency: Q00",
            file=StringIO(),
        )
        progress.update(4)
        progress.close()

    assert events[0].current == 0
    assert events[-1].current == 4
    assert events[-1].total == 4
    assert {event.description for event in events} == {"Quantum efficiency: Q00"}


def test_capture_qubex_progress_patches_spin_lock_spectroscopy() -> None:
    """Spin-lock's outer frequency sweep should be visible in QDash."""
    spin_lock = importlib.import_module("qubex.contrib.experiment.spin_lock_relaxation")

    events: list[TaskProgress] = []
    with capture_qubex_progress(events.append, task_name="CheckSpinLockSpectroscopy"):
        list(
            _service_tqdm(spin_lock)(
                range(2),
                desc="Spin-lock spectroscopy: Q00",
                file=StringIO(),
            )
        )

    assert events[0].current == 0
    assert events[-1].current == 2
    assert events[-1].total == 2
    assert {event.description for event in events} == {"Spin-lock spectroscopy: Q00"}


def test_readout_mist_progress_labels_both_acquisition_phases() -> None:
    """MIST should expose its calibration and population sweeps as two phases."""
    from qubex.experiment.services import measurement_service

    events: list[TaskProgress] = []
    with capture_qubex_progress(
        events.append,
        task_name="CheckReadoutMIST",
        plan=ProgressPlan(2, 2),
    ):
        list(
            _service_tqdm(measurement_service)(
                range(2), desc="Sweeping parameters", disable=True, file=StringIO()
            )
        )
        list(
            _service_tqdm(measurement_service)(
                range(3), desc="Sweeping parameters", disable=True, file=StringIO()
            )
        )

    assert events[0].phase == 1
    assert events[-1].phase == 2
    assert all(event.has_multiple_phases for event in events)
    assert {event.description for event in events} == {"Readout MIST acquisition"}


def test_gef_relaxation_progress_labels_both_acquisition_phases() -> None:
    """GEF relaxation should expose its calibration and population sweeps as two phases."""
    from qubex.experiment.services import measurement_service

    events: list[TaskProgress] = []
    with capture_qubex_progress(
        events.append,
        task_name="CheckGEFRelaxation",
        plan=ProgressPlan(2, 2),
    ):
        list(
            _service_tqdm(measurement_service)(
                range(2), desc="Sweeping parameters", disable=True, file=StringIO()
            )
        )
        list(
            _service_tqdm(measurement_service)(
                range(3), desc="Sweeping parameters", disable=True, file=StringIO()
            )
        )

    assert events[0].phase == 1
    assert events[-1].phase == 2
    assert all(event.has_multiple_phases for event in events)
    assert {event.description for event in events} == {"GEF relaxation acquisition"}


def test_capture_qubex_progress_selects_cpmg_frequency_sweep() -> None:
    """CPMG progress should follow frequencies instead of the outer repeat loop."""
    cpmg = importlib.import_module("qubex.contrib.experiment.cpmg_noise_spectroscopy")

    events: list[TaskProgress] = []
    with capture_qubex_progress(events.append, task_name="CheckCPMGNoiseSpectroscopy"):
        list(_service_tqdm(cpmg)(range(1), desc="CPMG repetitions", file=StringIO()))
        list(_service_tqdm(cpmg)(range(3), desc="Q00 frequencies", file=StringIO()))

    assert events[0].current == 0
    assert events[-1].current == 3
    assert events[-1].total == 3
    assert {event.description for event in events} == {"Q00 frequencies"}


def test_rabi_progress_labels_disabled_qubex_sweep() -> None:
    """Disabled internal bars should count and receive a task-specific label."""
    from qubex.experiment.services import measurement_service

    events: list[TaskProgress] = []
    with capture_qubex_progress(events.append, task_name="CheckRabi"):
        list(
            _service_tqdm(measurement_service)(
                range(4),
                desc="Sweeping parameters",
                disable=True,
                file=StringIO(),
            )
        )

    assert events[0].current == 0
    assert events[-1].current == 4
    assert events[-1].total == 4
    assert {event.description for event in events} == {"Rabi time sweep"}


def test_capture_qubex_progress_is_scoped_to_context() -> None:
    """A reporter should not receive tqdm events after its context exits."""
    from qubex.experiment.services import characterization_service

    events: list[TaskProgress] = []
    with capture_qubex_progress(events.append):
        list(_service_tqdm(characterization_service)(range(1), file=StringIO()))

    reported_count = len(events)
    list(_service_tqdm(characterization_service)(range(1), file=StringIO()))

    assert len(events) == reported_count


def test_capture_qubex_progress_ignores_nested_bars() -> None:
    """Nested qubex bars must not reset the task's outer progress."""
    from qubex.experiment.services import characterization_service

    events: list[TaskProgress] = []
    with capture_qubex_progress(events.append):
        for _ in _service_tqdm(characterization_service)(
            range(2), desc="outer sweep", file=StringIO()
        ):
            list(
                _service_tqdm(characterization_service)(
                    range(3), desc="inner sweep", file=StringIO()
                )
            )

    assert events
    assert {event.description for event in events} == {"outer sweep"}
    assert events[-1].current == 2
    assert events[-1].total == 2


def test_qubit_spectroscopy_reports_only_control_power_sweep() -> None:
    """Qubit spectroscopy should hide its frequency subrange implementation."""
    from qubex.experiment.services import characterization_service

    events: list[TaskProgress] = []
    with capture_qubex_progress(events.append, task_name="CheckQubitSpectroscopy"):
        list(
            _service_tqdm(characterization_service)(
                range(2), desc="qubit freq. scan subranges for Q00", file=StringIO()
            )
        )
        list(
            _service_tqdm(characterization_service)(
                range(3), desc="control power sweep for Q00", file=StringIO()
            )
        )

    assert events
    assert {event.description for event in events} == {"control power sweep for Q00"}
    assert events[-1].current == 3


def test_resonator_spectroscopy_ignores_setup_and_subrange_bars() -> None:
    """Resonator spectroscopy should report only its readout power sweep."""
    from qubex.experiment.services import characterization_service

    events: list[TaskProgress] = []
    with capture_qubex_progress(events.append, task_name="CheckResonatorSpectroscopy"):
        list(
            _service_tqdm(characterization_service)(
                range(2), desc="electrical delay for Q00", file=StringIO()
            )
        )
        list(
            _service_tqdm(characterization_service)(
                range(4), desc="resonator freq. scan subranges for Q00", file=StringIO()
            )
        )
        list(_service_tqdm(characterization_service)(range(5), file=StringIO()))

    assert events
    assert {event.description for event in events} == {"readout power sweep"}
    assert events[-1].current == 5
