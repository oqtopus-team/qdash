"""Dask worker sizing for the multiprocess calibration runners."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from qdash.workflow.service._internal.execution import dask_runner, parallel_tasks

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
    monkeypatch.setattr(dask_runner, "DaskTaskRunner", make_runner)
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
    return run(targets, plan=object(), worker=object())


_RUNNERS = [
    ("run_qubit_calibrations_parallel", "0"),
    ("run_coupling_calibrations_parallel", "0-1"),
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
