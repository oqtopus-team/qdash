"""The qdash-plugin-sdk conformance kit accepts the ``qubex`` plugin's spec, manifest, and backend.

The spec, entry point, and manifest checks need neither the ``qubex`` library nor QDash: the
spec module imports only the plugin SDK and the configuration tree layer, which the isolation
check enforces. Resolving the spec's references imports the adapter and task modules, which
need the ``qubex`` library of the plugin's backend extra. The backend lifecycle check replaces
``qubex.Experiment`` with a stand-in, so it runs without hardware.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk.testing import (
    assert_backend_conforms,
    assert_manifest_conforms,
    assert_plugin_entry_point_isolation,
    assert_valid_plugin_spec,
    isolated_task_registry,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.manifest import MANIFEST
from qdash_qubex.plugin import PLUGIN

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

# The hardware library, the numerical stack, and the modules the worker imports on demand.
FORBIDDEN = ("qubex", "numpy", "scipy", "pint", "qdash_qubex.backend", "qdash_qubex.tasks")


def test_spec_is_valid() -> None:
    assert_valid_plugin_spec(PLUGIN)


def test_entry_point_stays_light() -> None:
    module = assert_plugin_entry_point_isolation(
        "qdash_qubex.plugin:PLUGIN", extra_forbidden_prefixes=FORBIDDEN
    )

    assert module.PLUGIN is PLUGIN


def test_manifest_conforms() -> None:
    [backend] = PLUGIN.backends

    assert backend.manifest is MANIFEST
    assert_manifest_conforms(MANIFEST, expected_name="qubex")


def test_spec_references_resolve() -> None:
    # Imports the adapter and every task module, and resolves the bundled task catalog.
    with isolated_task_registry("qdash_qubex.tasks"):
        assert_valid_plugin_spec(PLUGIN, check_references=True)


def test_backend_conforms_on_a_stand_in_experiment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    experiment = MagicMock()
    experiment.return_value.calib_note = json.dumps({"rabi_params": {"Q00": {"r2": 0.9}}})
    monkeypatch.setattr("qubex.Experiment", experiment)
    # update_note resolves the qubit label from the chip document; there is no database here.
    monkeypatch.setattr(
        "qdash_qubex.backend.labels.qid_to_label_from_chip", lambda *_args, **_kwargs: "Q00"
    )
    config_dir = tmp_path / "config"
    params_dir = tmp_path / "params"
    config_dir.mkdir()
    params_dir.mkdir()
    store = MagicMock()
    store.latest_master_note.return_value = None
    store.create_master_note.return_value = {}
    backend = QubexBackend(
        {
            "task_type": "qubit",
            "qids": ["0"],
            "chip_id": "conformance",
            "classifier_dir": str(tmp_path / "classifiers"),
            "config_dir": str(config_dir),
            "params_dir": str(params_dir),
            "note_path": str(tmp_path / "calib_note.json"),
        },
        calibration_note_store=store,
        mux_mapping=MuxMapping.legacy(),
    )

    assert_backend_conforms(backend, expected_name="qubex")

    experiment.assert_called_once()
    experiment.return_value.connect.assert_called_once_with()
    experiment.return_value.disconnect.assert_called_once_with()
    store.merge_master_note.assert_called_once()
