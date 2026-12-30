"""The Dask clients V2 submits batches with: the shared cluster's, or one of their own."""

from __future__ import annotations

from importlib import import_module
from typing import Any

import pytest

from qdash.workflow.service._internal.execution import dask_runner

distributed = pytest.importorskip("distributed")


def _quiet_cluster(**settings: Any) -> Any:
    """The shared cluster ``persistent_dask_cluster`` starts, on any free HTTP port."""
    return distributed.LocalCluster(**{**settings, "dashboard_address": ":0"})


@pytest.fixture
def shared_clusters(monkeypatch: pytest.MonkeyPatch) -> None:
    # The test session replaces Prefect, so prefect-dask, which the scope needs, is unseen.
    monkeypatch.setattr(dask_runner, "_DASK_AVAILABLE", True)
    monkeypatch.setattr(dask_runner, "LocalCluster", _quiet_cluster)


def test_outside_a_scope_there_is_no_shared_scheduler() -> None:
    assert dask_runner.active_dask_scheduler_address() is None


@pytest.mark.usefixtures("shared_clusters")
def test_clients_inside_a_scope_connect_to_its_one_cluster() -> None:
    with dask_runner.persistent_dask_cluster(n_workers=1):
        address = dask_runner.active_dask_scheduler_address()
        assert address is not None
        assert dask_runner.active_dask_scheduler_address() == address
        for _ in range(2):
            with dask_runner.dask_client() as client:
                assert client.scheduler.address == address
                assert client.submit(sum, [1, 2], pure=False).result() == 3
            # Closing the client leaves the shared cluster running.
            assert client.status == "closed"
        with dask_runner.dask_client() as client:
            assert client.submit(sum, [3], pure=False).result() == 3
    assert dask_runner.active_dask_scheduler_address() is None


def test_a_client_outside_a_scope_brings_and_closes_its_own_cluster() -> None:
    with dask_runner.dask_client(n_workers=1) as client:
        assert client.submit(sum, [1, 2], pure=False).result() == 3
        # Never the default client: nothing else submits to this cluster by accident.
        with pytest.raises(ValueError, match="No clients found"):
            distributed.default_client()
        cluster = client.cluster
    assert client.status == "closed"
    assert cluster.status.name == "closed"


def test_without_distributed_a_client_says_what_to_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(name: str) -> Any:
        if name == "distributed":
            raise ImportError(name)
        return import_module(name)

    monkeypatch.setattr(dask_runner, "import_module", missing)

    with pytest.raises(ImportError, match="distributed is required"), dask_runner.dask_client():
        pass


def test_a_client_refuses_an_invalid_worker_count() -> None:
    with pytest.raises(ValueError, match="n_workers"), dask_runner.dask_client(n_workers=0):
        pass
