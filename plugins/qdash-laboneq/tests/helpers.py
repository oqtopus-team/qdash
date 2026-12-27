"""Helpers the tests share: example paths, backend options, the task runner's call sequence."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import yaml

PLUGIN_DIR = Path(__file__).resolve().parents[1]
EXAMPLES = PLUGIN_DIR / "examples"
DESCRIPTOR = EXAMPLES / "emulation" / "device_setup.yaml"
QPU = EXAMPLES / "emulation" / "qpu.json"


def qpu_document() -> dict[str, Any]:
    return json.loads(QPU.read_text(encoding="utf-8"))


def device_setup(*serials: str) -> dict[str, Any]:
    """The example descriptor with its instruments' serials replaced, in file order."""
    document = yaml.safe_load(DESCRIPTOR.read_text(encoding="utf-8"))
    instruments = [entry for entries in document["instruments"].values() for entry in entries]
    for entry, serial in zip(instruments, serials, strict=False):
        entry["address"] = serial
    return document


def backend_options(mode: str = "emulation", **overrides: object) -> dict[str, object]:
    options: dict[str, object] = {
        "mode": mode,
        "device_setup": str(DESCRIPTOR),
        "qpu": copy.deepcopy(qpu_document()),
        "setup_name": "test_setup",
        "lock_timeout_s": 5.0,
        "poll_interval_s": 0.01,
        "connect_timeout_s": 5.0,
        "run_timeout_s": 5.0,
    }
    if mode == "hardware":
        options["server_host"] = "dataserver.lab.test"
    options.update(overrides)
    return options


def execute(task, backend, qid="0"):
    """Drive the steps the QDash task runner calls for one qid."""
    task.resolve_inputs(backend, qid)
    task.prepare_run(backend, qid)
    run = task.run(backend, qid)
    raw = task.extract_raw_data(backend, qid, run)
    post = task.postprocess(backend, qid, run)
    return run, raw, post


class StoredCalibration:
    """Stored calibration of each qid, shaped like QubitDocument.data."""

    def __init__(self, data: dict[str, dict[str, dict[str, object]]]) -> None:
        self.data = data

    def get_qubit_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        return self.data.get(qid, {})

    def get_coupling_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        return {}
