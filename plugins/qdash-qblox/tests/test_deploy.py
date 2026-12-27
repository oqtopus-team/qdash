"""The Compose overlay's backend options: the documented dummy demo runs out of the box."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import DUMMY_DIR
from task_helpers import StoredCalibration, execute

from qdash_qblox.backend import QbloxBackend, QbloxBackendOptions
from qdash_qblox.tasks.one_qubit_coarse import CheckT1

OVERLAY = Path(__file__).resolve().parents[1] / "deploy" / "compose.qblox.yaml"
# Compose's ${VAR}, ${VAR:-default}, and ${VAR:?error} forms, the only ones the overlay uses.
_VARIABLE = re.compile(r"\$\{(?P<name>\w+)(?::(?P<op>[-?])(?P<arg>[^}]*))?\}")


def _interpolate(text: str, environment: dict[str, str]) -> str:
    def value(match: re.Match[str]) -> str:
        name, op, arg = str(match["name"]), match["op"], str(match["arg"] or "")
        given = environment.get(name, "")
        if given != "":
            return given
        if op == "-":
            return str(arg)
        raise KeyError(f"{name}: {arg}")

    return _VARIABLE.sub(value, text)


def overlay_options(**environment: str) -> dict[str, Any]:
    """The qblox backend options the overlay's plugins.yaml gives under ``environment``."""
    yaml = pytest.importorskip("yaml")
    overlay = yaml.safe_load(OVERLAY.read_text(encoding="utf-8"))
    content = _interpolate(overlay["configs"]["qblox-plugins"]["content"], environment)
    options = yaml.safe_load(content)["backends"]["qblox"]["options"]
    # The worker mounts QBLOX_CONFIG_DIR, by default the dummy examples, at /qblox-config.
    for key in ("hardware_config", "quantum_device"):
        options[key] = options[key].replace("/qblox-config", str(DUMMY_DIR))
    return options


def test_the_mode_has_no_default():
    with pytest.raises(KeyError, match="QBLOX_MODE"):
        overlay_options()


def test_the_default_dummy_demo_runs_without_qblox_scheduler_or_qblox_applications(
    monkeypatch, tmp_path
):
    # The demo image has neither the transmon element package nor, here, qblox-scheduler; an
    # import of either would fail the run.
    for module in ("qblox_scheduler", "qblox_applications"):
        monkeypatch.setitem(sys.modules, module, None)
    options = overlay_options(QBLOX_MODE="dummy")
    assert options["dummy_cluster"] is False
    options["output_dir"] = str(tmp_path)

    backend = QbloxBackend({"chip_id": "qblox-chip", "backend_options": options})
    backend.bind_calibration_data_provider(StoredCalibration())
    backend.connect()
    run, _, post = execute(CheckT1(), backend)
    backend.disconnect()

    assert run.raw_result.is_replay
    assert post.validation_error in (None, "")
    assert any(warning.code == "replay_data" for warning in post.warnings)


def test_a_dummy_cluster_is_opt_in_and_refused_in_hardware_mode():
    assert overlay_options(QBLOX_MODE="dummy", QBLOX_DUMMY_CLUSTER="true")["dummy_cluster"]
    hardware = overlay_options(QBLOX_MODE="hardware")
    assert QbloxBackendOptions.from_mapping(hardware).mode == "hardware"
    with pytest.raises(ValueError, match="dummy_cluster"):
        QbloxBackendOptions.from_mapping(
            overlay_options(QBLOX_MODE="hardware", QBLOX_DUMMY_CLUSTER="true")
        )
