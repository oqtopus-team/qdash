"""Replay datasets: the shipped files, exact matching, and refusal of anything else."""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import numpy as np
import pytest

from qdash_qblox.backend.replay import (
    BUNDLED_REPLAY_DIR,
    REPLAY_FORMAT,
    ReplayError,
    ReplayMismatchError,
    ReplayStore,
    ReplayUnavailableError,
    load_replay_dataset,
)
from qdash_qblox.backend.session import ScheduleRequest
from qdash_qblox.replay_fixtures import default_requests, dummy_native_config, generate_all


def request(**overrides: Any) -> ScheduleRequest:
    base = ScheduleRequest(
        name="qblox.t1",
        element="q0",
        build=lambda element: None,
        axes={"delay_ns": np.arange(16, 200_016, 4_000, dtype=float)},
        parameters={"repetitions": 1024},
        inputs={"readout_frequency_hz": 7.6e9},
    )
    return dataclasses.replace(base, **overrides)


def test_the_shipped_datasets_are_exactly_what_the_generator_makes():
    generated = generate_all()
    shipped = {
        path.relative_to(BUNDLED_REPLAY_DIR): path.read_text(encoding="utf-8")
        for path in BUNDLED_REPLAY_DIR.rglob("*.json")
    }
    assert shipped == generated
    assert len(shipped) == 10


def test_every_shipped_dataset_is_marked_synthetic():
    for path in BUNDLED_REPLAY_DIR.rglob("*.json"):
        dataset = load_replay_dataset(path)
        assert dataset.origin == "synthetic"
        assert "not a physical measurement" in dataset.description
        assert len(dataset.sha256) == 64


def test_every_default_request_is_served():
    store = ReplayStore(BUNDLED_REPLAY_DIR)
    for item in default_requests(dummy_native_config()):
        dataset = store.lookup(item)
        assert dataset.signal.shape == (item.points,)
        assert dataset.mismatches(item) == ()


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"axes": {"delay_ns": np.arange(16, 100_016, 4_000, dtype=float)}}, "25 points"),
        ({"axes": {"delay_ns": np.arange(20, 200_020, 4_000, dtype=float)}}, "spans"),
        ({"axes": {"delay_s": np.arange(16, 200_016, 4_000, dtype=float)}}, "sweep axes"),
        ({"parameters": {"repetitions": 512}}, "'repetitions' = 512"),
        ({"parameters": {"repetitions": 1024, "extra": 1}}, "'extra'"),
    ],
)
def test_any_other_sweep_or_setting_is_refused(overrides, fragment):
    with pytest.raises(ReplayMismatchError) as raised:
        ReplayStore(BUNDLED_REPLAY_DIR).lookup(request(**overrides))
    assert any(fragment in difference for difference in raised.value.differences)
    assert "not served as a measurement" in str(raised.value)


def test_other_inputs_are_reported_not_matched():
    store = ReplayStore(BUNDLED_REPLAY_DIR)
    shifted = request(inputs={"readout_frequency_hz": 7.61e9})
    dataset = store.lookup(shifted)
    provenance = store.provenance(dataset, shifted)
    assert provenance["replay_inputs_differ"] == ["readout_frequency_hz"]
    assert provenance["replay_recorded_inputs"] == {"readout_frequency_hz": 7.6e9}


def test_a_missing_dataset_is_never_synthesized(tmp_path):
    with pytest.raises(ReplayUnavailableError, match="never synthesizes"):
        ReplayStore(tmp_path).lookup(request())
    with pytest.raises(ReplayUnavailableError):
        ReplayStore(BUNDLED_REPLAY_DIR).lookup(request(element="q7"))


@pytest.mark.parametrize(
    "document",
    [
        "not json",
        json.dumps({"format": "other"}),
        json.dumps({"format": REPLAY_FORMAT, "program": "p", "element": "q0"}),
        json.dumps(
            {
                "format": REPLAY_FORMAT,
                "program": "p",
                "element": "q0",
                "origin": "x",
                "axes": {"a": [1, 2, 3]},
                "signal": {"real": [1, 2], "imag": [0, 0]},
            }
        ),
    ],
)
def test_malformed_datasets_are_rejected(tmp_path, document):
    path = tmp_path / "bad.json"
    path.write_text(document, encoding="utf-8")
    with pytest.raises(ReplayError):
        load_replay_dataset(path)


@pytest.mark.parametrize(
    ("real", "imag"),
    [
        ([1.0], [0.0, 0.0, 0.0]),
        ([1.0, 2.0, 3.0], [0.0]),
        ([[1.0, 2.0, 3.0]], [[0.0, 0.0, 0.0]]),
        ([1.0, 2.0], [0.0, 0.0, 0.0]),
    ],
)
def test_signal_parts_that_would_broadcast_are_rejected(tmp_path, real, imag):
    path = tmp_path / "bad.json"
    document = {
        "format": REPLAY_FORMAT,
        "program": "p",
        "element": "q0",
        "origin": "x",
        "axes": {"a": [1, 2, 3]},
        "signal": {"real": real, "imag": imag},
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ReplayError, match="same length"):
        load_replay_dataset(path)
