from __future__ import annotations

import copy
import os
import sys
import threading
import time
from typing import Any

import pytest

from qdash_qblox.backend.config import read_json_document
from qdash_qblox.configs import example_config_dir

# Importing qdash.workflow connects to MongoDB unless ENV=test, as in QDash's own tests.
os.environ["ENV"] = "test"

DUMMY_DIR = example_config_dir("dummy")
HARDWARE_DIR = example_config_dir("hardware")
LAB_IP = "192.0.2.10"


def hardware_documents(ip: str | None = LAB_IP) -> tuple[dict[str, Any], dict[str, Any]]:
    """The hardware template with the lab's Cluster address filled in."""
    hardware = read_json_document(HARDWARE_DIR / "hardware_config.json")
    hardware["hardware_description"]["cluster0"]["ip"] = ip
    return hardware, read_json_document(HARDWARE_DIR / "quantum_device.json")


@pytest.fixture
def fake_qblox(monkeypatch):
    """Install the qblox_scheduler and QCoDeS stand-ins for one test."""
    import fake_qblox

    fake_qblox.reset()
    monkeypatch.setitem(sys.modules, "qblox_scheduler", fake_qblox.fake_qblox_module())
    for name, module in fake_qblox.fake_qcodes_modules().items():
        monkeypatch.setitem(sys.modules, name, module)
    yield fake_qblox
    _wait_for_abandoned_calls()
    fake_qblox.reset()


def _wait_for_abandoned_calls(timeout_s: float = 10.0) -> None:
    """Let connections a test abandoned finish, so their instrument locks are released.

    An abandoned connection keeps its Clusters locked until its thread ends; one left running
    would hold the process-wide lock into the next test in this worker.
    """
    deadline = time.monotonic() + timeout_s
    for thread in threading.enumerate():
        if thread.name.startswith("qdash-qblox-"):
            thread.join(max(0.0, deadline - time.monotonic()))


@pytest.fixture
def dummy_options() -> dict[str, object]:
    return {
        "mode": "dummy",
        "hardware_config": str(DUMMY_DIR / "hardware_config.json"),
        "quantum_device": str(DUMMY_DIR / "quantum_device.json"),
        "device_element_modules": [],
        "lock_timeout_s": 5.0,
        "poll_interval_s": 0.01,
    }


@pytest.fixture
def hardware_options() -> dict[str, object]:
    hardware, device = hardware_documents()
    return {
        "mode": "hardware",
        "hardware_config": copy.deepcopy(hardware),
        "quantum_device": copy.deepcopy(device),
        "device_element_modules": [],
        "lock_timeout_s": 5.0,
        "poll_interval_s": 0.01,
    }


@pytest.fixture
def make_backend(fake_qblox, dummy_options, hardware_options):
    """Build a QbloxBackend on the default runtime, with qblox_scheduler faked."""
    from qdash_qblox.backend import QbloxBackend

    def factory(mode: str = "dummy", **overrides: object):
        options = dict(dummy_options if mode == "dummy" else hardware_options)
        options.update(overrides)
        return QbloxBackend({"chip_id": "qblox-chip", "backend_options": options})

    return factory
