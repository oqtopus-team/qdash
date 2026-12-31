"""Dask worker sizing for the multiprocess calibration runners."""

from __future__ import annotations

import contextvars
import json
import logging
import subprocess
import sys
import textwrap
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.calibration import OneQubit, QubitTargets, TaskCall
from qdash.workflow import CalibrationSession
from qdash.workflow.execution import dask_cluster as dask_runner
from qdash.workflow.execution.barriers import parallel_tasks
from qdash.workflow.service.spec_runner import SpecRunOutcome
from tests.qdash.workflow.context_helpers import granted_context

if TYPE_CHECKING:
    from collections.abc import Callable

ENV = dask_runner.MAX_PARALLEL_WORKERS_ENV
MEMORY_ENV = dask_runner.DASK_WORKER_MEMORY_LIMIT_ENV
# A hardware task must fail, not rerun on another worker, when its worker dies.
NO_REPLAY = {"allowed_failures": 0}


class _RecordingRunner:
    def __init__(self, cluster_kwargs: dict[str, Any]) -> None:
        self.cluster_kwargs = cluster_kwargs


@pytest.fixture
def runners(monkeypatch: pytest.MonkeyPatch) -> list[_RecordingRunner]:
    """Replace Dask and Prefect's flow so no cluster starts; record each runner."""
    created: list[_RecordingRunner] = []

    def make_runner(*, cluster_kwargs: dict[str, Any]) -> _RecordingRunner:
        runner = _RecordingRunner(cluster_kwargs)
        created.append(runner)
        return runner

    def fake_flow(*, task_runner: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        assert task_runner is created[-1]
        return lambda fn: lambda *args: {"ran": len(args)}

    monkeypatch.setattr(dask_runner, "_DASK_AVAILABLE", True)
    monkeypatch.setattr(dask_runner, "_isolated_runner_class", lambda: make_runner)
    monkeypatch.setattr(dask_runner, "flow", fake_flow)
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.delenv(MEMORY_ENV, raising=False)
    return created


@pytest.mark.parametrize("value", [None, ""])
def test_unset_or_empty_uses_default(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, value)
    assert dask_runner.resolve_max_parallel_workers() == 16


@pytest.mark.parametrize(("value", "expected"), [("1", 1), ("4", 4), ("32", 32)])
def test_valid_override(monkeypatch: pytest.MonkeyPatch, value: str, expected: int) -> None:
    monkeypatch.setenv(ENV, value)
    assert dask_runner.resolve_max_parallel_workers() == expected


@pytest.mark.parametrize("value", ["0", "-2", "abc", "3.5", "   ", "true", "1e3", "٣"])
def test_invalid_value_raises(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(ENV, value)
    with pytest.raises(ValueError, match=ENV) as excinfo:
        dask_runner.resolve_max_parallel_workers()
    assert repr(value) in str(excinfo.value)


def _call(runner_name: str, targets: list[Any]) -> Any:
    run = getattr(parallel_tasks, runner_name)
    return run(targets, plan=object(), worker=object(), open_session=object())


_RUNNERS = [
    ("run_qubit_calibrations_parallel", "0"),
    ("run_mux_calibrations_parallel", ["0", "1", "2", "3"]),
    ("run_mux_chunks_parallel", [["0", "1"], ["4", "5"]]),
]


@pytest.mark.parametrize(("runner_name", "target"), _RUNNERS)
@pytest.mark.parametrize(
    ("task_count", "max_workers", "expected"),
    [(3, None, 3), (20, None, 16), (3, "8", 3), (10, "4", 4), (1, "1", 1)],
)
def test_parallel_runner_clamps_workers(
    monkeypatch: pytest.MonkeyPatch,
    runners: list[_RecordingRunner],
    runner_name: str,
    target: Any,
    task_count: int,
    max_workers: str | None,
    expected: int,
) -> None:
    if max_workers is not None:
        monkeypatch.setenv(ENV, max_workers)

    result = _call(runner_name, [target] * task_count)

    assert result
    assert [r.cluster_kwargs for r in runners] == [
        {
            "n_workers": expected,
            "threads_per_worker": 1,
            "processes": True,
            "scheduler_kwargs": NO_REPLAY,
        }
    ]


@pytest.mark.parametrize(("runner_name", "target"), _RUNNERS)
def test_parallel_runner_without_targets_starts_no_cluster(
    runners: list[_RecordingRunner], runner_name: str, target: Any
) -> None:
    del target
    assert _call(runner_name, []) == {}
    assert runners == []


def test_invalid_env_fails_before_cluster_starts(
    monkeypatch: pytest.MonkeyPatch, runners: list[_RecordingRunner]
) -> None:
    monkeypatch.setenv(ENV, "0")
    with pytest.raises(ValueError, match=ENV):
        _call("run_qubit_calibrations_parallel", ["0", "1"])
    assert runners == []


def test_explicit_n_workers_is_passed_through(runners: list[_RecordingRunner]) -> None:
    dask_runner.get_dask_task_runner(5)
    dask_runner.get_dask_task_runner()

    assert [r.cluster_kwargs["n_workers"] for r in runners] == [5, 16]


@pytest.mark.parametrize("value", [None, "", "   "])
def test_unset_memory_limit_keeps_dask_default(
    monkeypatch: pytest.MonkeyPatch, runners: list[_RecordingRunner], value: str | None
) -> None:
    if value is not None:
        monkeypatch.setenv(MEMORY_ENV, value)

    dask_runner.get_dask_task_runner(2)

    assert "memory_limit" not in runners[-1].cluster_kwargs


def test_memory_limit_env_is_passed_to_the_cluster(
    monkeypatch: pytest.MonkeyPatch, runners: list[_RecordingRunner]
) -> None:
    monkeypatch.setenv(MEMORY_ENV, " 2GiB ")

    _call("run_qubit_calibrations_parallel", ["0", "1"])

    assert [r.cluster_kwargs for r in runners] == [
        {
            "n_workers": 2,
            "threads_per_worker": 1,
            "processes": True,
            "scheduler_kwargs": NO_REPLAY,
            "memory_limit": "2GiB",
        }
    ]


def test_the_scheduler_never_replays_a_task_whose_worker_died(
    runners: list[_RecordingRunner],
) -> None:
    dask_runner.get_dask_task_runner(3)

    assert runners[-1].cluster_kwargs["scheduler_kwargs"] == {"allowed_failures": 0}


class _FakeCluster:
    def __init__(self, address: str, kwargs: dict[str, Any]) -> None:
        self.scheduler_address = address
        self.kwargs = kwargs
        self.closed = False
        self.close_error: Exception | None = None

    def close(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


@dataclass
class _Recorded:
    clusters: list[_FakeCluster] = field(default_factory=list)
    runner_kwargs: list[dict[str, Any]] = field(default_factory=list)
    # Set to hold each new cluster's construction until ``release`` is set.
    starting: threading.Event | None = None
    release: threading.Event = field(default_factory=threading.Event)


@pytest.fixture
def shared(monkeypatch: pytest.MonkeyPatch) -> _Recorded:
    """Replace LocalCluster, DaskTaskRunner, and flow; record clusters and runner arguments."""
    recorded = _Recorded()

    def make_cluster(**kwargs: Any) -> _FakeCluster:
        if recorded.starting is not None:
            recorded.starting.set()
            recorded.release.wait(5.0)
        cluster = _FakeCluster(f"tcp://127.0.0.1:{8786 + len(recorded.clusters)}", kwargs)
        recorded.clusters.append(cluster)
        return cluster

    def make_runner(**kwargs: Any) -> dict[str, Any]:
        recorded.runner_kwargs.append(kwargs)
        return kwargs

    def fake_flow(*, task_runner: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        assert task_runner is recorded.runner_kwargs[-1]
        return lambda fn: lambda *args: {"ran": len(args)}

    monkeypatch.setattr(dask_runner, "_DASK_AVAILABLE", True)
    monkeypatch.setattr(dask_runner, "LocalCluster", make_cluster)
    monkeypatch.setattr(dask_runner, "DaskTaskRunner", make_runner)
    monkeypatch.setattr(dask_runner, "_isolated_runner_class", lambda: make_runner)
    monkeypatch.setattr(dask_runner, "flow", fake_flow)
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.delenv(MEMORY_ENV, raising=False)
    return recorded


def _flow_fn(*args: Any) -> Any:
    return dict.fromkeys(args)


def _active() -> object:
    return dask_runner._shared_cluster.get()


def test_persistent_cluster_starts_lazily(shared: _Recorded) -> None:
    with dask_runner.persistent_dask_cluster():
        assert _active() is not None
        assert dask_runner.run_dask_flow(_flow_fn, 0) == {}

    assert shared.clusters == []
    assert shared.runner_kwargs == []
    assert _active() is None


def test_persistent_cluster_is_reused_across_calls(shared: _Recorded) -> None:
    with dask_runner.persistent_dask_cluster():
        _call("run_qubit_calibrations_parallel", ["0", "1"])
        _call("run_mux_calibrations_parallel", [["0", "1", "2", "3"]] * 5)
        _call("run_qubit_calibrations_parallel", ["2"] * 20)
        [cluster] = shared.clusters
        assert not cluster.closed

    assert cluster.closed
    assert shared.runner_kwargs == [{"address": cluster.scheduler_address}] * 3


def test_persistent_cluster_keeps_the_per_call_settings(
    monkeypatch: pytest.MonkeyPatch, shared: _Recorded
) -> None:
    monkeypatch.setenv(ENV, "6")
    monkeypatch.setenv(MEMORY_ENV, "2GiB")

    with dask_runner.persistent_dask_cluster():
        _call("run_qubit_calibrations_parallel", ["0"])

    # Sized to the cap, not to the first call's single task, since later calls differ.
    assert [c.kwargs for c in shared.clusters] == [
        {
            "n_workers": 6,
            "threads_per_worker": 1,
            "processes": True,
            "scheduler_kwargs": NO_REPLAY,
            "memory_limit": "2GiB",
            "dashboard_address": None,
        }
    ]


def test_persistent_cluster_explicit_n_workers(shared: _Recorded) -> None:
    with dask_runner.persistent_dask_cluster(n_workers=3):
        _call("run_qubit_calibrations_parallel", ["0"] * 10)

    assert shared.clusters[0].kwargs["n_workers"] == 3


def test_persistent_cluster_closes_and_resets_when_the_body_raises(shared: _Recorded) -> None:
    class StageFailedError(RuntimeError):
        pass

    def failing_run() -> None:
        with dask_runner.persistent_dask_cluster():
            _call("run_qubit_calibrations_parallel", ["0", "1"])
            raise StageFailedError

    with pytest.raises(StageFailedError):
        failing_run()

    [cluster] = shared.clusters
    assert cluster.closed
    assert _active() is None


def test_nested_scope_reuses_the_outer_cluster(shared: _Recorded) -> None:
    with dask_runner.persistent_dask_cluster():
        outer = _active()
        with dask_runner.persistent_dask_cluster(n_workers=2):
            assert _active() is outer
            _call("run_qubit_calibrations_parallel", ["0"])
        [cluster] = shared.clusters
        # The inner scope leaves the cluster to the outer one.
        assert not cluster.closed
        _call("run_qubit_calibrations_parallel", ["0"])

    assert len(shared.clusters) == 1
    assert cluster.closed
    assert cluster.kwargs["n_workers"] == 16


def test_outside_a_scope_each_call_starts_its_own_cluster(shared: _Recorded) -> None:
    with dask_runner.persistent_dask_cluster():
        pass
    _call("run_qubit_calibrations_parallel", ["0", "1"])
    _call("run_qubit_calibrations_parallel", ["0"])

    assert shared.clusters == []
    per_call = {"threads_per_worker": 1, "processes": True, "scheduler_kwargs": NO_REPLAY}
    assert shared.runner_kwargs == [
        {"cluster_kwargs": {"n_workers": 2, **per_call}},
        {"cluster_kwargs": {"n_workers": 1, **per_call}},
    ]


def test_scope_without_dask_is_a_no_op(monkeypatch: pytest.MonkeyPatch, shared: _Recorded) -> None:
    monkeypatch.setattr(dask_runner, "_DASK_AVAILABLE", False)

    with dask_runner.persistent_dask_cluster():
        assert _active() is None
        with pytest.raises(ImportError, match="prefect-dask"):
            _call("run_qubit_calibrations_parallel", ["0"])

    assert shared.clusters == []


def test_calibration_session_run_shares_one_cluster(
    monkeypatch: pytest.MonkeyPatch, shared: _Recorded
) -> None:
    def run_spec_calibration_with_runtime(*_: Any) -> SpecRunOutcome:
        _call("run_qubit_calibrations_parallel", ["0", "1"])
        _call("run_qubit_calibrations_parallel", ["2"])
        return SpecRunOutcome(results=cast("Any", {}), run_identity={}, execution_ids=())

    monkeypatch.setattr(
        "qdash.workflow.service.runs.run_spec_calibration_with_runtime",
        run_spec_calibration_with_runtime,
    )
    monkeypatch.setattr(
        "qdash.workflow.service.runs.load_flow_default_run_parameters",
        lambda project_id, flow_name: {},
    )
    session = CalibrationSession.from_context(granted_context(project_id="project-1"))

    session.run(QubitTargets(["0"]), [OneQubit(tasks=[TaskCall(name="CheckRabi")])])

    [cluster] = shared.clusters
    assert cluster.closed
    assert shared.runner_kwargs == [{"address": cluster.scheduler_address}] * 2
    assert _active() is None


@pytest.mark.parametrize("bad", [0, -1, True, False, 1.5, "2"])
def test_worker_counts_must_be_positive_ints(shared: _Recorded, bad: Any) -> None:
    with pytest.raises(ValueError, match="int of at least 1"):
        dask_runner.get_dask_task_runner(bad)
    with pytest.raises(ValueError, match="int of at least 1"):  # noqa: SIM117 - entering raises
        with dask_runner.persistent_dask_cluster(n_workers=bad):
            pass

    assert shared.clusters == [] and _active() is None


def test_closing_waits_for_a_cluster_being_started_and_closes_it(shared: _Recorded) -> None:
    shared.starting = threading.Event()
    with dask_runner.persistent_dask_cluster():
        context = contextvars.copy_context()
        caller = threading.Thread(
            target=context.run, args=(dask_runner.run_dask_flow, _flow_fn, 1, "0")
        )
        caller.start()
        assert shared.starting.wait(5.0)
        # Let the start finish only once the scope is already closing.
        threading.Timer(0.2, shared.release.set).start()
    caller.join(5.0)

    [cluster] = shared.clusters
    assert cluster.closed


def test_a_context_copied_before_the_scope_closed_starts_no_cluster(shared: _Recorded) -> None:
    with dask_runner.persistent_dask_cluster():
        context = contextvars.copy_context()

    with pytest.raises(RuntimeError, match="already closed"):
        context.run(dask_runner.run_dask_flow, _flow_fn, 1, "0")
    assert shared.clusters == []


def test_a_failed_close_never_masks_the_interrupt_of_the_body(
    shared: _Recorded, caplog: pytest.LogCaptureFixture
) -> None:
    def interrupted() -> None:
        with dask_runner.persistent_dask_cluster():
            _call("run_qubit_calibrations_parallel", ["0"])
            shared.clusters[0].close_error = OSError("scheduler unreachable")
            raise KeyboardInterrupt

    with caplog.at_level(logging.ERROR), pytest.raises(KeyboardInterrupt):
        interrupted()

    assert shared.clusters[0].closed and _active() is None
    assert "Closing the shared Dask cluster failed" in caplog.text


def test_a_failed_close_after_a_successful_body_is_raised(shared: _Recorded) -> None:
    def completed() -> None:
        with dask_runner.persistent_dask_cluster():
            _call("run_qubit_calibrations_parallel", ["0"])
            shared.clusters[0].close_error = OSError("scheduler unreachable")

    with pytest.raises(OSError, match="scheduler unreachable"):
        completed()

    assert _active() is None


# Runs in a fresh interpreter: the test suite stubs Prefect, and this needs the real
# Prefect-Dask runner and real Dask schedulers (in-process, so it stays fast).
_AMBIENT_CLIENT_PROBE = textwrap.dedent(
    """
    import json

    import distributed

    from qdash.workflow.execution import dask_cluster as dask_runner


    def in_process(**kwargs):
        return distributed.LocalCluster(**{**kwargs, "processes": False})


    def failures(dask_scheduler):
        return dask_scheduler.allowed_failures


    def scheduler_of_worker():
        return distributed.get_worker().scheduler.address


    dask_runner.LocalCluster = in_process
    with (
        distributed.LocalCluster(
            n_workers=1,
            processes=False,
            dashboard_address=None,
            scheduler_kwargs={"allowed_failures": 1},
        ) as ambient_cluster,
        distributed.Client(ambient_cluster) as ambient,
    ):
        with dask_runner.persistent_dask_cluster(n_workers=1):
            # Prefect runs a flow on a duplicate of the runner it is given.
            plain = dask_runner.DaskTaskRunner(address="tcp://127.0.0.1:1").duplicate()
            with plain:
                plain_address = plain.client.scheduler.address
            runner = dask_runner._task_runner(2).duplicate()
            with runner:
                client = runner.client
                scoped = {
                    "address": client.scheduler.address,
                    "allowed_failures": client.run_on_scheduler(failures),
                    "ran_on": client.submit(scheduler_of_worker, pure=False).result(),
                }
            ambient_still_default = distributed.get_client() is ambient
        print(json.dumps({
            "ambient": ambient.scheduler.address,
            "plain": plain_address,
            "scoped": scoped,
            "ambient_still_default": ambient_still_default,
        }))
    """
)


def test_a_scope_never_runs_on_an_ambient_default_client() -> None:
    pytest.importorskip("distributed")
    done = subprocess.run(  # noqa: S603 - our own interpreter and script
        [sys.executable, "-I", "-c", _AMBIENT_CLIENT_PROBE],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout.strip().splitlines()[-1])

    # Prefect's own runner would submit to the ambient client, which replays tasks.
    assert seen["plain"] == seen["ambient"]
    assert seen["scoped"]["address"] != seen["ambient"]
    assert seen["scoped"]["allowed_failures"] == 0
    assert seen["scoped"]["ran_on"] == seen["scoped"]["address"]
    assert seen["ambient_still_default"]


_UNSCOPED_AMBIENT_CLIENT_PROBE = textwrap.dedent(
    """
    import json

    import distributed

    from qdash.workflow.execution import dask_cluster as dask_runner


    def in_process(**kwargs):
        return distributed.LocalCluster(**{**kwargs, "processes": False})


    def failures(dask_scheduler):
        return dask_scheduler.allowed_failures


    def scheduler_of_worker():
        return distributed.get_worker().scheduler.address


    dask_runner.LocalCluster = in_process
    with (
        distributed.LocalCluster(
            n_workers=1,
            processes=False,
            dashboard_address=None,
            scheduler_kwargs={"allowed_failures": 1},
        ) as ambient_cluster,
        distributed.Client(ambient_cluster) as ambient,
    ):
        cluster_kwargs = dask_runner._cluster_kwargs(1)
        plain = dask_runner.DaskTaskRunner(cluster_kwargs=cluster_kwargs).duplicate()
        with plain:
            plain_address = plain.client.scheduler.address
        runner = dask_runner.get_dask_task_runner(1).duplicate()
        with runner:
            client = runner.client
            own = {
                "address": client.scheduler.address,
                "allowed_failures": client.run_on_scheduler(failures),
                "ran_on": client.submit(scheduler_of_worker, pure=False).result(),
            }
        ambient_still_default = distributed.get_client() is ambient
        print(json.dumps({
            "ambient": ambient.scheduler.address,
            "plain": plain_address,
            "own": own,
            "ambient_still_default": ambient_still_default,
        }))
    """
)


def test_an_unscoped_runner_never_runs_on_an_ambient_default_client() -> None:
    pytest.importorskip("distributed")
    done = subprocess.run(  # noqa: S603 - our own interpreter and script
        [sys.executable, "-I", "-c", _UNSCOPED_AMBIENT_CLIENT_PROBE],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout.strip().splitlines()[-1])

    # Prefect's own runner would submit to the ambient client instead of its own cluster.
    assert seen["plain"] == seen["ambient"]
    assert seen["own"]["address"] != seen["ambient"]
    assert seen["own"]["allowed_failures"] == 0
    assert seen["own"]["ran_on"] == seen["own"]["address"]
    assert seen["ambient_still_default"]
