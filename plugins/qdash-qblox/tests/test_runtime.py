"""The runtime: hardware and dummy modes, no silent fallback, lifecycle and cleanup."""

from __future__ import annotations

import sys
import threading
import time
from typing import TYPE_CHECKING

import numpy as np
import pytest
from conftest import hardware_documents
from task_helpers import StoredCalibration, execute

from qdash_qblox.backend import (
    AbandonedCallError,
    AcquisitionError,
    DummyModeError,
    HardwareModeError,
    InstrumentBusyError,
    InstrumentLease,
    NativeConfigError,
    ScheduleRequest,
)
from qdash_qblox.backend.config import NativeConfig, preflight_problems
from qdash_qblox.backend.runtime import (
    MISSING_QBLOX_MESSAGE,
    call_with_timeout,
    extract_signal,
    session_hardware_config,
)
from qdash_qblox.backend.session import abandoned_call
from qdash_qblox.tasks.one_qubit_coarse import CheckRabi, CheckT1

if TYPE_CHECKING:
    from collections.abc import Callable


def test_hardware_mode_connects_live_clusters_with_the_native_documents(make_backend, fake_qblox):
    backend = make_backend("hardware")
    backend.connect()
    [agent] = fake_qblox.FakeHardwareAgent.instances
    assert agent.create_dummy_connections is False
    [(name, description)] = agent.hardware_configuration["hardware_description"].items()
    # The connection's own instrument name, at the configured address.
    assert name.startswith("cluster0_qdash_")
    assert description["ip"] == "192.0.2.10"
    assert backend.native_config.clusters()[0].name == "cluster0"
    assert {name: c.is_dummy for name, c in agent.clusters.items()} == {"cluster0": False}
    assert "hardware mode" in backend.version()
    assert "qblox-scheduler" in backend.version()
    backend.disconnect()


def test_hardware_mode_never_falls_back_to_a_dummy_cluster(make_backend, fake_qblox):
    # The HardwareAgent itself would create a dummy Cluster here; the backend refuses.
    fake_qblox.FakeHardwareAgent.force_dummy = True
    backend = make_backend("hardware")
    with pytest.raises(HardwareModeError, match="never falls back"):
        backend.connect()
    assert not backend.is_connected
    [agent] = fake_qblox.FakeHardwareAgent.instances
    assert agent.runs == []
    assert agent.clusters["cluster0"].closed
    assert fake_qblox.REGISTRY == {}
    assert agent.instrument_coordinator.closed


def test_hardware_mode_without_an_address_fails_the_preflight_before_connecting(
    make_backend, fake_qblox
):
    hardware, device = hardware_documents(ip=None)
    backend = make_backend("hardware", hardware_config=hardware, quantum_device=device)
    with pytest.raises(NativeConfigError, match="never falls back"):
        backend.connect()
    assert fake_qblox.FakeHardwareAgent.instances == []


def test_dummy_mode_refuses_a_cluster_that_came_up_connected(make_backend, fake_qblox):
    fake_qblox.FakeHardwareAgent.force_live = True
    with pytest.raises(DummyModeError, match="never touch hardware"):
        make_backend("dummy").connect()


def test_a_failed_hardware_run_never_returns_replay_data(make_backend, fake_qblox):
    backend = make_backend("hardware")
    backend.bind_calibration_data_provider(StoredCalibration())
    fake_qblox.FakeHardwareAgent.fail_run = TimeoutError("no acquisition")
    with pytest.raises(TimeoutError, match="no acquisition"):
        execute(CheckT1(), backend)
    [agent] = fake_qblox.FakeHardwareAgent.instances
    # The sequencers were stopped after the failure.
    assert agent.instrument_coordinator.stops == 1


def test_cancellation_stops_the_instruments_and_disconnect_closes_them(make_backend, fake_qblox):
    backend = make_backend("hardware")
    backend.bind_calibration_data_provider(StoredCalibration())
    fake_qblox.FakeHardwareAgent.fail_run = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        execute(CheckT1(), backend)
    [agent] = fake_qblox.FakeHardwareAgent.instances
    assert agent.instrument_coordinator.stops == 1
    backend.disconnect()
    assert agent.clusters["cluster0"].closed
    assert agent.components["cluster0"].closed
    assert fake_qblox.REGISTRY == {}
    assert agent.instrument_coordinator.closed
    assert not backend.is_connected


def test_the_result_timeout_and_dataset_saving_reach_the_hardware_agent(
    make_backend, fake_qblox, tmp_path
):
    backend = make_backend("hardware", result_timeout_s=42.5, output_dir=str(tmp_path))
    backend.bind_calibration_data_provider(StoredCalibration())
    execute(CheckT1(), backend)
    [agent] = fake_qblox.FakeHardwareAgent.instances
    assert agent.output_dir == str(tmp_path)
    assert agent.runs[0]["timeout"] == 43
    assert agent.runs[0]["save"] is True


def test_a_hung_connection_times_out_and_is_closed(make_backend, fake_qblox):
    fake_qblox.FakeHardwareAgent.connect_delay_s = 0.5
    backend = make_backend("hardware", connect_timeout_s=0.05)
    start = time.monotonic()
    with pytest.raises(TimeoutError, match="connect the Qblox Clusters"):
        backend.connect()
    assert time.monotonic() - start < 0.4
    [agent] = fake_qblox.FakeHardwareAgent.instances
    # The cleanup runs on the connection's own thread once it returns, not on the caller's.
    assert agent.instrument_coordinator.closed is False
    assert _wait_for(lambda: agent.instrument_coordinator.closed)


def _wait_for(predicate: Callable[[], object], timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def test_a_connection_that_finishes_after_the_timeout_is_closed_when_it_does(
    make_backend, fake_qblox
):
    fake_qblox.FakeHardwareAgent.connect_delay_s = 0.1
    backend = make_backend("hardware", connect_timeout_s=0.01)
    with pytest.raises(TimeoutError, match="connect the Qblox Clusters"):
        backend.connect()
    [agent] = fake_qblox.FakeHardwareAgent.instances
    assert agent.clusters == {}
    assert _wait_for(lambda: "cluster0" in agent.clusters)
    cluster = agent.clusters["cluster0"]
    assert _wait_for(lambda: cluster.closed)
    assert cluster.closed is True
    assert agent.components["cluster0"].closed is True
    assert _wait_for(lambda: fake_qblox.REGISTRY == {})
    assert agent.instrument_coordinator.closed is True
    # One cleanup, on the abandoned thread while the lease is still held.
    assert agent.instrument_coordinator.stops == 1
    assert not backend.is_connected


def _lease_is_free(key: str = "ip-192.0.2.10") -> bool:
    probe = InstrumentLease(key, timeout_s=0.01, poll_interval_s=0.01)
    try:
        probe.acquire()
    except InstrumentBusyError:
        return False
    probe.release()
    return True


@pytest.mark.parametrize("late", ["fails", "succeeds"])
def test_an_abandoned_connection_keeps_the_cluster_claimed_until_it_is_cleaned_up(
    make_backend, fake_qblox, late
):
    gate = threading.Event()
    finished = threading.Event()
    first_agent = []

    def block_the_first_attempt(agent) -> None:
        if first_agent and agent is not first_agent[0]:
            return
        first_agent.append(agent)
        try:
            gate.wait(5)
            if late == "fails":
                raise ConnectionError("192.0.2.10 refused the late connection")
        finally:
            finished.set()

    fake_qblox.FakeHardwareAgent.connect_hook = block_the_first_attempt
    abandoned = make_backend("hardware", connect_timeout_s=0.05, lock_timeout_s=0.05)
    with pytest.raises(AbandonedCallError, match="connect the Qblox Clusters"):
        abandoned.connect()

    # While the abandoned connector still runs, nothing else may reach the Cluster: it
    # could still create, or recreate over, a Cluster named cluster0.
    other = make_backend("hardware", lock_scope="session", lock_timeout_s=0.05)
    with pytest.raises(InstrumentBusyError, match=r"ip-192\.0\.2\.10"):
        other.connect()
    with pytest.raises(InstrumentBusyError):
        abandoned.connect()
    assert not _lease_is_free()
    [old] = fake_qblox.FakeHardwareAgent.instances
    # Nothing is torn down under the still-running connector; its thread does that.
    assert old.instrument_coordinator.closed is False

    gate.set()
    assert finished.wait(5)
    assert _wait_for(_lease_is_free)
    # The lease came back only after the late cleanup closed the attempt's own instruments.
    if late == "fails":
        assert old.clusters == {}
    else:
        assert old.clusters["cluster0"].closed is True
        assert old.components["cluster0"].closed is True
    assert fake_qblox.REGISTRY == {}
    assert old.instrument_coordinator.stops == 1

    other.connect()
    live = fake_qblox.FakeHardwareAgent.instances[-1]
    held_cluster = live.clusters["cluster0"]
    time.sleep(0.05)
    assert held_cluster.closed is False
    assert held_cluster in fake_qblox.REGISTRY.values()
    assert not _lease_is_free()
    other.disconnect()
    assert held_cluster.closed is True
    assert _lease_is_free()


def test_the_fake_agent_recreates_a_cluster_registered_under_its_name(fake_qblox):
    hardware, device = hardware_documents()
    first = fake_qblox.FakeHardwareAgent(hardware, device)
    first.connect_clusters()
    second = fake_qblox.FakeHardwareAgent(hardware, device)
    second.connect_clusters()
    assert first.clusters["cluster0"].closed is True
    assert second.clusters["cluster0"].closed is False
    assert fake_qblox.REGISTRY["cluster0"] is second.clusters["cluster0"]


def test_a_handed_off_release_runs_once_after_the_late_cleanup():
    events = []
    gate = threading.Event()
    with pytest.raises(AbandonedCallError) as raised:
        call_with_timeout(gate.wait, 0.01, "wait", on_late=lambda: events.append("cleanup"))
    raised.value.hand_off(lambda: events.append("release"))
    assert events == []
    gate.set()
    assert _wait_for(lambda: events == ["cleanup", "release"])
    time.sleep(0.02)
    assert events == ["cleanup", "release"]
    # Handed off after the cleanup already ran: it runs at once, still exactly once.
    raised.value.hand_off(lambda: events.append("late hand-off"))
    assert events == ["cleanup", "release", "late hand-off"]


def test_a_failing_late_cleanup_still_releases():
    released = []
    gate = threading.Event()

    def broken_cleanup() -> None:
        raise RuntimeError("cleanup failed")

    with pytest.raises(AbandonedCallError) as raised:
        call_with_timeout(gate.wait, 0.01, "wait", on_late=broken_cleanup)
    raised.value.hand_off(lambda: released.append(True))
    gate.set()
    assert _wait_for(lambda: released == [True])


def test_call_with_timeout_runs_on_late_only_for_an_abandoned_call():
    late = []
    gate = threading.Event()
    with pytest.raises(TimeoutError):
        call_with_timeout(gate.wait, 0.01, "wait", on_late=lambda: late.append("closed"))
    assert late == []
    gate.set()
    assert _wait_for(lambda: late == ["closed"])

    result = call_with_timeout(lambda: 3, 1.0, "add", on_late=lambda: late.append("x"))
    assert result == 3
    time.sleep(0.02)
    assert late == ["closed"]


def test_connect_errors_reach_the_caller_and_the_next_connect_retries(make_backend, fake_qblox):
    fake_qblox.FakeHardwareAgent.fail_connect = ConnectionRefusedError("192.0.2.10")
    backend = make_backend("hardware")
    with pytest.raises(ConnectionRefusedError):
        backend.connect()
    fake_qblox.FakeHardwareAgent.fail_connect = None
    backend.connect()
    assert backend.is_connected
    assert len(fake_qblox.FakeHardwareAgent.instances) == 2
    backend.disconnect()


def test_dummy_mode_without_a_dummy_cluster_runs_nothing(make_backend, fake_qblox):
    backend = make_backend("dummy", dummy_cluster=False)
    backend.bind_calibration_data_provider(StoredCalibration())
    run, _, post = execute(CheckRabi(), backend)
    assert fake_qblox.FakeHardwareAgent.instances == []
    assert run.raw_result.provenance["schedule_executed"] is False
    assert "without executing the schedule" in post.warnings[0].message
    assert backend.version() == "qdash-qblox replay (no qblox-scheduler execution)"


def test_dummy_mode_reads_a_custom_replay_dir(make_backend, tmp_path):
    backend = make_backend("dummy", dummy_cluster=False, replay_dir=str(tmp_path))
    backend.bind_calibration_data_provider(StoredCalibration())
    from qdash_qblox.backend import ReplayUnavailableError

    with pytest.raises(ReplayUnavailableError, match=str(tmp_path)):
        execute(CheckT1(), backend)


def test_missing_qblox_scheduler_names_the_worker_extra(make_backend, monkeypatch):
    monkeypatch.setitem(sys.modules, "qblox_scheduler", None)
    with pytest.raises(ImportError, match="worker extra") as raised:
        make_backend("hardware").connect()
    assert str(raised.value) == MISSING_QBLOX_MESSAGE


def test_a_missing_device_element_module_names_the_option(make_backend):
    backend = make_backend("dummy", device_element_modules=["qdash_missing_elements_module"])
    with pytest.raises(ImportError, match="device_element_modules"):
        backend.connect()


def _request(points=3):
    return ScheduleRequest(
        name="qblox.t1",
        element="q0",
        build=lambda element: None,
        axes={"delay_ns": np.arange(points, dtype=float) + 16},
    )


class _Var:
    def __init__(self, values):
        self.values = values


def test_extract_signal_reads_the_averaged_acquisitions():
    values = np.array([1 + 1j, 2, 3])
    np.testing.assert_array_equal(extract_signal({"S_21": _Var(values)}, _request()), values)


def test_extract_signal_averages_unaveraged_repetitions():
    values = np.array([[1, 2, 3], [3, 4, 5]], dtype=complex)
    np.testing.assert_array_equal(
        extract_signal({"S_21": _Var(values)}, _request()), np.array([2, 3, 4])
    )


@pytest.mark.parametrize("dataset", [{}, {"S_21": _Var(np.zeros(4))}, {"S_21": _Var(np.zeros(0))}])
def test_extract_signal_refuses_acquisitions_that_do_not_fit(dataset):
    with pytest.raises(AcquisitionError):
        extract_signal(dataset, _request())


def test_call_with_timeout_returns_and_reraises():
    assert call_with_timeout(lambda: 3, 1.0, "add") == 3
    with pytest.raises(ValueError, match="boom"):
        call_with_timeout(lambda: (_ for _ in ()).throw(ValueError("boom")), 1.0, "fail")


def _interrupt_qblox_joins(monkeypatch, *, after_finish: bool = False) -> None:
    """Make waiting on the plugin's connection thread raise KeyboardInterrupt."""
    original = threading.Thread.join

    def join(self, timeout=None):
        if not self.name.startswith("qdash-qblox-"):
            return original(self, timeout)
        if after_finish:
            original(self, 5)
        raise KeyboardInterrupt

    monkeypatch.setattr(threading.Thread, "join", join)


def test_an_interrupted_wait_abandons_the_call_and_defers_the_release(monkeypatch):
    events = []
    gate = threading.Event()
    _interrupt_qblox_joins(monkeypatch)
    with pytest.raises(KeyboardInterrupt) as raised:
        call_with_timeout(gate.wait, 5.0, "wait", on_late=lambda: events.append("cleanup"))
    monkeypatch.undo()
    abandoned = abandoned_call(raised.value)
    assert isinstance(abandoned, AbandonedCallError)
    assert "Interrupted" in str(abandoned)
    abandoned.hand_off(lambda: events.append("release"))
    assert events == []
    gate.set()
    assert _wait_for(lambda: events == ["cleanup", "release"])


def test_an_interrupt_after_the_call_finished_is_a_plain_interrupt(monkeypatch):
    late = []
    _interrupt_qblox_joins(monkeypatch, after_finish=True)
    with pytest.raises(KeyboardInterrupt) as raised:
        call_with_timeout(lambda: 1, 5.0, "add", on_late=lambda: late.append(True))
    monkeypatch.undo()
    assert abandoned_call(raised.value) is None
    time.sleep(0.02)
    assert late == []


def test_an_interrupted_connect_keeps_the_cluster_claimed_until_cleanup(
    make_backend, fake_qblox, monkeypatch
):
    gate = threading.Event()
    fake_qblox.FakeHardwareAgent.connect_hook = lambda agent: gate.wait(5)
    backend = make_backend("hardware", lock_timeout_s=0.05)
    _interrupt_qblox_joins(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        backend.connect()
    monkeypatch.undo()
    assert not backend.is_connected
    [agent] = fake_qblox.FakeHardwareAgent.instances
    assert not _lease_is_free()
    assert agent.instrument_coordinator.closed is False
    gate.set()
    assert _wait_for(_lease_is_free)
    assert agent.instrument_coordinator.closed is True
    assert agent.clusters["cluster0"].closed is True


def test_a_blocking_teardown_of_an_abandoned_connect_never_delays_the_caller(
    make_backend, fake_qblox
):
    connected = threading.Event()
    stop_released = threading.Event()
    fake_qblox.FakeHardwareAgent.connect_hook = lambda agent: connected.wait(5)
    fake_qblox.FakeCoordinator.stop_hook = lambda: stop_released.wait(5)
    backend = make_backend("hardware", connect_timeout_s=0.05, lock_timeout_s=0.05)
    start = time.monotonic()
    with pytest.raises(AbandonedCallError):
        backend.connect()
    assert time.monotonic() - start < 0.4
    [agent] = fake_qblox.FakeHardwareAgent.instances

    connected.set()
    # The connector returned and its cleanup is stuck in stop(): the lease stays held.
    time.sleep(0.05)
    assert agent.instrument_coordinator.stops == 0
    assert not _lease_is_free()
    stop_released.set()
    assert _wait_for(_lease_is_free)
    assert agent.instrument_coordinator.stops == 1
    assert agent.instrument_coordinator.closed is True


def test_two_backends_naming_their_clusters_alike_never_replace_each_other(
    make_backend, fake_qblox
):
    # Two labs both call their Cluster "cluster0": different addresses, so different locks.
    lab_a = make_backend("hardware", lock_scope="session")
    lab_b_hardware, _ = hardware_documents(ip="192.0.2.20")
    lab_b = make_backend("hardware", hardware_config=lab_b_hardware, lock_scope="session")
    for backend in (lab_a, lab_b):
        backend.bind_calibration_data_provider(StoredCalibration())
    lab_a.connect()
    lab_b.connect()
    agent_a, agent_b = fake_qblox.FakeHardwareAgent.instances
    cluster_a, cluster_b = agent_a.clusters["cluster0"], agent_b.clusters["cluster0"]

    # Interleaved runs: the coordinator resolves components by their global names.
    execute(CheckT1(), lab_a)
    execute(CheckT1(), lab_b)
    execute(CheckRabi(), lab_a)

    assert cluster_a.closed is False
    assert cluster_b.closed is False
    assert [run["dispatched_to"] for run in agent_a.runs] == [[cluster_a], [cluster_a]]
    assert [run["dispatched_to"] for run in agent_b.runs] == [[cluster_b]]
    assert cluster_a.ip == "192.0.2.10"
    assert cluster_b.ip == "192.0.2.20"
    lab_b.disconnect()
    assert cluster_b.closed is True
    assert cluster_a.closed is False
    execute(CheckT1(), lab_a)
    assert agent_a.runs[-1]["dispatched_to"] == [cluster_a]
    lab_a.disconnect()


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def test_a_connection_renames_tuple_edges_and_tuple_fan_outs():
    hardware, device = hardware_documents()
    # An inline configuration may give edges, and fan-out targets, as tuples.
    hardware["connectivity"]["graph"] = [
        (source, tuple(targets) if isinstance(targets, list) else targets)
        for source, targets in hardware["connectivity"]["graph"]
    ]
    graph = hardware["connectivity"]["graph"]
    assert any(isinstance(targets, tuple) for _, targets in graph), "needs a tuple fan-out"
    config = NativeConfig(hardware_config=hardware, quantum_device=device)
    assert preflight_problems(config, "hardware") == []

    renamed, _ = session_hardware_config(config, suffix="abc")
    renamed_config = NativeConfig(hardware_config=renamed, quantum_device=device)

    assert preflight_problems(renamed_config, "hardware") == []
    assert not [text for text in _strings(renamed) if text.startswith("cluster0.")]
    for (source, targets), (old_source, old_targets) in zip(
        renamed["connectivity"]["graph"], graph, strict=True
    ):
        assert source == old_source.replace("cluster0.", "cluster0_qdash_abc.", 1)
        assert type(targets) is type(old_targets)
        assert targets == old_targets


def test_a_connection_renames_its_clusters_everywhere_the_configuration_names_them():
    hardware, device = hardware_documents()
    hardware["hardware_options"]["digitization_thresholds"] = {
        "cluster0.module4.complex_input_0": {"in_threshold_primary": 0.5}
    }
    config = NativeConfig(hardware_config=hardware, quantum_device=device)
    renamed, names = session_hardware_config(config, suffix="abc")

    assert names == {"cluster0": "cluster0_qdash_abc"}
    assert list(renamed["hardware_description"]) == ["cluster0_qdash_abc"]
    assert (
        renamed["hardware_description"]["cluster0_qdash_abc"]
        == (hardware["hardware_description"]["cluster0"])
    )
    endpoints = [edge[0] for edge in renamed["connectivity"]["graph"]]
    assert endpoints and all(e.startswith("cluster0_qdash_abc.module") for e in endpoints)
    assert list(renamed["hardware_options"]["digitization_thresholds"]) == [
        "cluster0_qdash_abc.module4.complex_input_0"
    ]
    # Port-clock keys and device ports never name a Cluster and stay as they are.
    assert (
        renamed["hardware_options"]["modulation_frequencies"]
        == (hardware["hardware_options"]["modulation_frequencies"])
    )
    assert renamed["connectivity"]["graph"][0][1] == hardware["connectivity"]["graph"][0][1]
    # The backend's own view keeps the configured names.
    assert list(config.hardware_config["hardware_description"]) == ["cluster0"]
    assert (
        session_hardware_config(config)[1]["cluster0"]
        != session_hardware_config(config)[1]["cluster0"]
    )
