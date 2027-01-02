from __future__ import annotations

import copy
import os
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from fake_runner import FakeCluster

    from qdash_qm.backend import QMBackend

# Workflow entry points connect to MongoDB unless ENV=test, as in QDash's own tests.
os.environ["ENV"] = "test"


def _qubit(index: int) -> dict[str, Any]:
    return {
        "id": f"q{index}",
        "xy": {
            "opx_output": f"#/wiring/qubits/q{index}/xy/opx_output",
            "intermediate_frequency": -100_000_000,
            "operations": {"x180": {"length": 40, "amplitude": 0.2}},
        },
        "resonator": {
            "opx_output": f"#/wiring/qubits/q{index}/rr/opx_output",
            "intermediate_frequency": 50_000_000,
            "operations": {"readout": {"length": 1000, "amplitude": 0.05}},
        },
    }


QUAM_STATE: dict[str, Any] = {
    "__class__": "quam_builder.architecture.superconducting.qpu.FixedFrequencyQuam",
    "qubits": {"q0": _qubit(0), "q1": _qubit(1)},
}
QUAM_WIRING: dict[str, Any] = {
    "wiring": {
        "qubits": {
            "q0": {"xy": {"opx_output": "con1/1"}, "rr": {"opx_output": "con1/2"}},
            "q1": {"xy": {"opx_output": "con1/3"}, "rr": {"opx_output": "con1/4"}},
        }
    },
    "network": {"host": "127.0.0.1", "cluster_name": "lab_cluster"},
}


@pytest.fixture
def quam_state() -> dict[str, Any]:
    return copy.deepcopy(QUAM_STATE)


@pytest.fixture
def cluster() -> FakeCluster:
    from fake_runner import FakeCluster

    return FakeCluster()


def build_backend(cluster: FakeCluster, **backend_options: object) -> QMBackend:
    """Return a ``QMBackend`` on ``cluster``'s offline runner; also usable outside pytest."""
    from fake_runner import FakeQMRunner

    from qdash_qm.backend import QMBackend

    options: dict[str, object] = {
        "host": "127.0.0.1",
        "cluster_name": "lab_cluster",
        "quam_state": copy.deepcopy(QUAM_STATE),
        "quam_wiring": copy.deepcopy(QUAM_WIRING),
        "lock_timeout_s": 5.0,
        "poll_interval_s": 0.01,
    }
    options.update(backend_options)
    return QMBackend(
        {"chip_id": "qm-chip", "project_id": "p", "backend_options": options},
        runner_factory=lambda opts, state: FakeQMRunner(cluster, opts, state),
    )


@pytest.fixture
def make_backend(cluster):
    def factory(**backend_options: object):
        return build_backend(cluster, **backend_options)

    return factory
