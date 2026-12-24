"""Opt-in smoke test on a real Qblox Cluster; never runs by default or in CI.

Run it from a worker host next to the instrument, with the backend extra and the transmon
element package installed and the lab's native files prepared (see the README):

    QDASH_QBLOX_HARDWARE_TEST=1 \\
    QDASH_QBLOX_HARDWARE_CONFIG=/path/hardware_config.json \\
    QDASH_QBLOX_QUANTUM_DEVICE=/path/quantum_device.json \\
    QDASH_QBLOX_QID=0 \\
      uv run pytest plugins/qdash-qblox/tests/test_real_backend.py -m real_backend -q

It connects in hardware mode, runs resonator spectroscopy, qubit spectroscopy, and Rabi on
one qubit, and checks each result is a live acquisition. It writes no native file.
"""

from __future__ import annotations

import importlib.util
import os

import pytest
from task_helpers import StoredCalibration, execute

from qdash_qblox.backend import QbloxBackend
from qdash_qblox.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckResonatorSpectroscopy,
)

pytestmark = [
    pytest.mark.real_backend,
    pytest.mark.skipif(
        os.environ.get("QDASH_QBLOX_HARDWARE_TEST") != "1",
        reason="set QDASH_QBLOX_HARDWARE_TEST=1 to run on a real Qblox Cluster",
    ),
    pytest.mark.skipif(
        importlib.util.find_spec("qblox_scheduler") is None,
        reason="needs the backend extra (qblox-scheduler)",
    ),
]


def test_smoke_test_acquires_live_on_the_cluster() -> None:
    backend = QbloxBackend(
        {
            "backend_options": {
                "mode": "hardware",
                "hardware_config": os.environ["QDASH_QBLOX_HARDWARE_CONFIG"],
                "quantum_device": os.environ["QDASH_QBLOX_QUANTUM_DEVICE"],
                "connect_timeout_s": 60.0,
                "result_timeout_s": 120.0,
            }
        }
    )
    qid = os.environ.get("QDASH_QBLOX_QID", "0")
    assert backend.preflight([qid]) == []
    stored = StoredCalibration()
    backend.bind_calibration_data_provider(stored)
    backend.connect()
    try:
        for task_cls in (CheckResonatorSpectroscopy, CheckQubitSpectroscopy, CheckRabi):
            run, raw, post = execute(task_cls(), backend, qid)
            assert run.raw_result.origin == "live"
            assert raw[0].source_type.endswith(":live")
            assert post.figures
            if post.validation_error is None:
                stored.store(qid, post.output_parameters)
    finally:
        backend.disconnect()
