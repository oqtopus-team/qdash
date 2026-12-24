"""The plugin passes the qdash-plugin-sdk conformance kit, and its tasks behave as documented."""

from __future__ import annotations

import importlib
import json
from typing import TYPE_CHECKING, cast

import pytest
from qdash.plugin_sdk import PreFitRawData, ResourceBusyError, RunResult
from qdash.plugin_sdk.testing import isolated_task_registry, run_plugin_conformance

from qdash_minimal_lab.backend import (
    MinimalLabBackend as Backend,
)
from qdash_minimal_lab.backend import (
    MinimalLabBusyError as BusyError,
)
from qdash_minimal_lab.backend import (
    MinimalLabLease as Lease,
)
from qdash_minimal_lab.backend.experiment import Acquisition, ExperimentRequest
from qdash_minimal_lab.plugin import BACKEND_NAME, MANIFEST, PLUGIN

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from qdash.plugin_sdk import BackendSessionConfig

ENTRY_POINT = "qdash_minimal_lab.plugin:PLUGIN"
CHECK_T1_MODULE = "qdash_minimal_lab.tasks.one_qubit_coarse"
# Add your control software's packages so the spec module never imports them.
FORBIDDEN = (
    "numpy",
    "qdash_minimal_lab.backend",
    "qdash_minimal_lab.tasks",
)
HARDWARE: BackendSessionConfig = {
    "chip_id": "chip",
    "backend_options": {"controller": "tcp://192.0.2.1:5000"},
}


def make_backend() -> Backend:
    return Backend({"chip_id": "conformance-chip"})


def t1_request(*, delays_us: Sequence[float], shots: int) -> ExperimentRequest:
    return ExperimentRequest(
        experiment="t1",
        qid="0",
        axis="delay_us",
        sweep=tuple(delays_us),
        shots=shots,
    )


def t1_acquisition(signal: Sequence[float]) -> Acquisition:
    return Acquisition(
        qid="0",
        experiment="t1",
        axis="delay_us",
        sweep=tuple(10.0 * index for index in range(len(signal))),
        signal=tuple(signal),
        shots=1024,
    )


class FakeRunner:
    """Stands in for the vendor SDK's runner, as a hardware-free test injects it."""

    def __init__(self) -> None:
        self.closed = False

    def run(self, request: ExperimentRequest) -> list[float]:
        return [0.5 for _ in request.sweep]

    def close(self) -> None:
        self.closed = True


def test_plugin_conforms() -> None:
    with isolated_task_registry("qdash_minimal_lab"):
        report = run_plugin_conformance(
            PLUGIN,
            entry_point=ENTRY_POINT,
            backend_factories={BACKEND_NAME: make_backend},
            extra_forbidden_prefixes=FORBIDDEN,
            check_references=True,
            # Every task measures, so each must save its data before postprocessing.
            require_raw_data=True,
        )

    assert report.backends == (BACKEND_NAME,)
    assert report.tasks == ((BACKEND_NAME, "CheckT1"),)
    assert report.catalog_tasks == ((BACKEND_NAME, "CheckT1"),)


def test_flow_templates_are_indexed_for_this_backend() -> None:
    directory = MANIFEST.resolve_flow_templates_dir()
    assert directory is not None
    index = json.loads((directory / "templates.json").read_text(encoding="utf-8"))

    assert index
    for entry in index:
        assert entry["backend"] == BACKEND_NAME
        source = (directory / entry["filename"]).read_text(encoding="utf-8")
        assert f"def {entry['function_name']}(" in source


def test_prepare_run_neither_connects_nor_claims_the_controller(tmp_path: Path) -> None:
    backend = Backend(
        {
            "chip_id": "chip",
            "backend_options": {"controller": "mock://prepare-run", "lock_dir": str(tmp_path)},
        }
    )
    with isolated_task_registry("qdash_minimal_lab.tasks"):
        task = importlib.import_module(CHECK_T1_MODULE).CheckT1()
        task.preprocess(backend, "0")
        task.resolve_run_parameters(backend, "0")
        task.prepare_run(backend, "0")

    assert not backend.is_connected
    # The controller is free: a lease that does not wait still gets it.
    with Lease("mock://prepare-run", timeout_s=0.0, lock_dir=tmp_path) as lease:
        assert lease.held


def test_prepare_run_rejects_an_invalid_sweep() -> None:
    backend = make_backend()
    with isolated_task_registry("qdash_minimal_lab.tasks"):
        task = importlib.import_module(CHECK_T1_MODULE).CheckT1()
        task.run_parameters["delays"].value = (100.0, 0.0, 11)
        with pytest.raises(ValueError, match="increasing"):
            task.prepare_run(backend, "0")

    assert not backend.is_connected


def test_an_experiment_request_keeps_a_read_only_copy_of_its_parameters() -> None:
    parameters = {"qubit_frequency_ghz": 5.0}
    request = ExperimentRequest(
        experiment="t1",
        qid="0",
        axis="delay_us",
        sweep=(0.0, 10.0),
        shots=1,
        parameters=parameters,
    )

    parameters["qubit_frequency_ghz"] = 6.0

    assert request.parameters == {"qubit_frequency_ghz": 5.0}
    # The type already says read-only; check that run time agrees.
    with pytest.raises(TypeError):
        cast("dict[str, float]", request.parameters)["qubit_frequency_ghz"] = 7.0


def test_raw_data_is_the_pre_fit_signal_and_its_sweep() -> None:
    acquisition = t1_acquisition([0.9, 0.6, 0.4])
    with isolated_task_registry("qdash_minimal_lab.tasks"):
        task = importlib.import_module(CHECK_T1_MODULE).CheckT1()
        [raw] = task.extract_raw_data(RunResult(raw_result=acquisition))

    assert isinstance(raw, PreFitRawData)
    assert raw.target == "0"
    assert raw.source_type == f"{BACKEND_NAME}.t1"
    assert raw.data.tolist() == [0.9, 0.6, 0.4]
    assert raw.axes["delay_us"].tolist() == [0.0, 10.0, 20.0]


def test_check_t1_rejects_a_poor_fit() -> None:
    backend = make_backend()
    flat = [0.5 + (0.1 if index % 2 else -0.1) for index in range(10)]
    with isolated_task_registry("qdash_minimal_lab.tasks"):
        task = importlib.import_module(CHECK_T1_MODULE).CheckT1()
        post = task.postprocess(
            backend, "execution", RunResult(raw_result=t1_acquisition(flat)), "0"
        )

    assert post.validation_error is not None
    assert post.validation_error.startswith("T1 fit is poor")
    assert post.output_parameters == {}
    assert set(post.quality_metrics) == {"r2"}
    assert post.quality_metrics["r2"] < task.r2_threshold
    assert len(post.figures) == 1


def test_lease_contention_raises_the_busy_error(tmp_path: Path) -> None:
    controller = "mock://contention"
    first = Lease(controller, timeout_s=0.0, lock_dir=tmp_path)
    second = Lease(controller, timeout_s=0.0, lock_dir=tmp_path)

    with first:
        assert first.lock_file is not None
        assert first.lock_file.parent == tmp_path
        with pytest.raises(BusyError, match=controller) as caught:
            second.acquire()

    assert isinstance(caught.value, ResourceBusyError)
    assert not second.held
    with second:
        assert second.held


def test_backend_options_are_validated() -> None:
    with pytest.raises(TypeError, match="lock_timeout_s"):
        Backend({"chip_id": "chip", "backend_options": {"lock_timeout_s": "soon"}})
    with pytest.raises(ValueError, match="lock_timeout_s"):
        Backend({"chip_id": "chip", "backend_options": {"lock_timeout_s": -1}})


def test_a_real_controller_needs_the_backend_extra() -> None:
    backend = Backend(HARDWARE)

    with pytest.raises(ImportError, match=r"\[backend\]"):
        backend.connect()
    assert not backend.is_connected


def test_an_injected_runner_drives_a_real_controller_without_the_sdk() -> None:
    runner = FakeRunner()
    backend = Backend(HARDWARE, runner_factory=lambda config: runner)

    acquisition = backend.get_instance().run(t1_request(delays_us=[0.0, 1.0], shots=8))
    backend.disconnect()

    assert acquisition.signal == (0.5, 0.5)
    assert acquisition.shots == 8
    assert runner.closed
