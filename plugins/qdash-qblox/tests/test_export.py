"""Write-back of accepted parameters to a native quantum_device.json."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime

import pytest
from conftest import DUMMY_DIR

from qdash.plugin_sdk import OutputParameterModel, ParamsApplyRecord
from qdash_qblox.backend import NativeConfigError, QuantumDeviceExporter
from qdash_qblox.backend.config import read_json_document

SOURCE = DUMMY_DIR / "quantum_device.json"


def exporter(target, source=SOURCE):
    return QuantumDeviceExporter(
        source=str(source),
        target=target,
        element_of=lambda qid: f"q{qid}",
        mode="hardware",
        clock=lambda: datetime(2026, 12, 22, 12, 0, tzinfo=UTC),
    )


def outputs(**values):
    units = {"qubit_frequency": "GHz", "readout_frequency": "GHz", "pi_amplitude": "a.u."}
    return {name: {"value": value, "unit": units.get(name, "μs")} for name, value in values.items()}


def test_accepted_parameters_land_in_native_units_and_nothing_else_changes(tmp_path):
    target = tmp_path / "quantum_device.json"
    changed = exporter(target).update(
        "0", outputs(qubit_frequency=5.1016, readout_frequency=7.60085, pi_amplitude=0.118, t1=40.0)
    )

    assert changed == {str(target)}
    before = read_json_document(SOURCE)
    after = read_json_document(target)
    q0 = after["elements"]["q0"]
    assert q0["clock_freqs"]["f01"] == pytest.approx(5.1016e9)
    assert q0["clock_freqs"]["readout"] == pytest.approx(7.60085e9)
    assert q0["rxy"]["amp180"] == 0.118
    # NaN fields survive the round trip, and every other field is untouched.
    assert math.isnan(q0["clock_freqs"]["f12"])
    for document in (before, after):
        for path in (("clock_freqs", "f01"), ("clock_freqs", "readout"), ("rxy", "amp180")):
            document["elements"]["q0"][path[0]].pop(path[1])
        document["elements"]["q0"]["clock_freqs"].pop("f12")
    assert after == before
    # T1 is characterization, never exported.
    assert "t1" not in json.dumps(after)


def test_every_export_is_versioned_and_audited(tmp_path):
    target = tmp_path / "quantum_device.json"
    export = exporter(target)
    export.update("0", outputs(pi_amplitude=0.118))
    export.update("1", outputs(qubit_frequency=5.2009))

    history = tmp_path / "quantum_device.json.history"
    versions = sorted(history.glob("*.json"))
    assert len(versions) == 2
    entries = [json.loads(line) for line in (history / "audit.jsonl").read_text().splitlines()]
    assert [entry["element"] for entry in entries] == ["q0", "q1"]
    first, second = entries
    assert first["sha256_before"] is None
    assert second["sha256_before"] == first["sha256_after"]
    assert first["mode"] == "hardware"
    [change] = second["changes"]
    assert change["field"] == "elements.q1.clock_freqs.f01"
    assert change["previous"] == 5.2e9
    assert change["written"] == pytest.approx(5.2009e9)
    assert change["qdash_unit"] == "GHz"
    assert versions[-1].read_bytes() == target.read_bytes()


def test_an_unchanged_value_writes_nothing_new(tmp_path):
    target = tmp_path / "quantum_device.json"
    export = exporter(target)
    export.update("0", outputs(pi_amplitude=0.2))
    assert export.update("0", outputs(pi_amplitude=0.2)) == set()
    lines = (tmp_path / "quantum_device.json.history" / "audit.jsonl").read_text().splitlines()
    assert len(lines) == 1


def test_parameter_models_and_other_frequency_units_are_converted(tmp_path):
    target = tmp_path / "quantum_device.json"
    model = OutputParameterModel(value=5_101.6, unit="MHz", value_type="float")
    exporter(target).update("0", {"qubit_frequency": model})
    assert read_json_document(target)["elements"]["q0"]["clock_freqs"]["f01"] == pytest.approx(
        5.1016e9
    )


@pytest.mark.parametrize(
    ("parameters", "error"),
    [
        ({"qubit_frequency": {"value": float("nan"), "unit": "GHz"}}, "finite"),
        ({"qubit_frequency": {"value": True, "unit": "GHz"}}, "finite"),
        ({"qubit_frequency": {"value": 1e308, "unit": "GHz"}}, "not finite in Hz"),
        ({"readout_frequency": {"value": -1e308, "unit": "GHz"}}, "not finite in Hz"),
        ({"qubit_frequency": {"value": 5.1, "unit": "μs"}}, "Cannot convert"),
        ({"pi_amplitude": {"value": 0.1, "unit": "GHz"}}, "Expected unit"),
    ],
)
def test_bad_values_are_refused_and_nothing_is_written(tmp_path, parameters, error):
    target = tmp_path / "quantum_device.json"
    with pytest.raises(ValueError, match=error):
        exporter(target).update("0", parameters)
    assert not target.exists()


def test_a_missing_element_or_field_is_refused(tmp_path):
    target = tmp_path / "quantum_device.json"
    with pytest.raises(NativeConfigError, match="no element 'q7'"):
        exporter(target).update("7", outputs(pi_amplitude=0.1))
    device = read_json_document(SOURCE)
    device["elements"]["q0"]["rxy"].pop("amp180")
    source = tmp_path / "source.json"
    source.write_text(json.dumps(device), encoding="utf-8")
    with pytest.raises(NativeConfigError, match="never adds fields"):
        exporter(target, source).update("0", outputs(pi_amplitude=0.1))


def test_a_failed_round_trip_restores_the_previous_file(tmp_path, monkeypatch):
    target = tmp_path / "quantum_device.json"
    export = exporter(target)
    export.update("0", outputs(pi_amplitude=0.11))
    before = target.read_bytes()

    def corrupt(self, expected):
        raise NativeConfigError("did not read back as written")

    monkeypatch.setattr(QuantumDeviceExporter, "_check_round_trip", corrupt)
    with pytest.raises(NativeConfigError):
        export.update("0", outputs(pi_amplitude=0.12))
    assert target.read_bytes() == before


def test_verify_rollback_and_restore_follow_the_params_updater_contract(tmp_path):
    target = tmp_path / "quantum_device.json"
    export = exporter(target)
    parameters = outputs(pi_amplitude=0.13, qubit_frequency=5.1011)
    assert export.target_files(parameters) == {str(target)}
    assert export.target_files(outputs(t1=3.0)) == set()
    snapshot = export.snapshot("0", parameters)
    assert snapshot == {str(target): None}

    record = ParamsApplyRecord()
    assert export.apply("0", parameters, record) == {str(target)}
    assert export.verify("0", parameters) == {str(target)}
    assert export.verify("0", outputs(pi_amplitude=0.5)) == set()

    result = export.rollback(record)
    assert result.removed_files == (str(target),)
    assert not target.exists()

    export.update("0", outputs(pi_amplitude=0.1))
    record = ParamsApplyRecord()
    export.apply("0", outputs(pi_amplitude=0.14, qubit_frequency=5.1013), record)
    # Someone else changes amp180 after the apply: that field is a conflict, f01 is restored.
    document = read_json_document(target)
    document["elements"]["q0"]["rxy"]["amp180"] = 0.15
    target.write_text(json.dumps(document), encoding="utf-8")
    result = export.rollback(record)
    assert result.restored == ("qubit_frequency@q0",)
    assert result.conflicts == ("pi_amplitude@q0",)
    assert read_json_document(target)["elements"]["q0"]["clock_freqs"]["f01"] == 5.1e9

    export.restore(snapshot)
    assert not target.exists()


def test_in_place_write_back_to_the_configured_file(tmp_path):
    source = tmp_path / "quantum_device.json"
    source.write_bytes(SOURCE.read_bytes())
    exporter(source, source).update("1", outputs(readout_frequency=7.7004))
    assert read_json_document(source)["elements"]["q1"]["clock_freqs"]["readout"] == pytest.approx(
        7.7004e9
    )


def test_an_overflowing_conversion_leaves_an_existing_export_untouched(tmp_path):
    target = tmp_path / "quantum_device.json"
    exporter(target).update("0", {"qubit_frequency": {"value": 5.2, "unit": "GHz"}})
    before = target.read_bytes()
    with pytest.raises(ValueError, match="not finite"):
        exporter(target).update("0", {"qubit_frequency": {"value": 1e308, "unit": "GHz"}})
    assert target.read_bytes() == before
    assert b"Infinity" not in target.read_bytes()


def test_a_failed_audit_restores_a_previous_export_and_leaves_no_history(tmp_path, monkeypatch):
    target = tmp_path / "quantum_device.json"
    export = exporter(target)
    export.update("0", outputs(qubit_frequency=5.2))
    before = target.read_bytes()
    history = sorted(path.name for path in export.history_dir.iterdir())
    audit_before = (export.history_dir / "audit.jsonl").read_bytes()

    def broken_append(*args, **kwargs):
        (export.history_dir / "audit.jsonl").open("a").write('{"partial": ')
        raise OSError("disk full")

    monkeypatch.setattr(export, "_append_audit", broken_append)
    with pytest.raises(OSError, match="disk full"):
        export.update("0", outputs(qubit_frequency=5.3))
    assert target.read_bytes() == before
    assert sorted(path.name for path in export.history_dir.iterdir()) == history
    assert (export.history_dir / "audit.jsonl").read_bytes() == audit_before


def test_a_history_path_that_is_a_file_fails_the_export_and_removes_the_new_target(tmp_path):
    target = tmp_path / "quantum_device.json"
    export = exporter(target)
    export.history_dir.write_text("not a directory")
    with pytest.raises(FileExistsError):
        export.update("0", outputs(qubit_frequency=5.2))
    assert not target.exists()
    assert export.history_dir.read_text() == "not a directory"


def test_rolling_back_a_created_file_keeps_a_concurrent_exports_fields(tmp_path):
    target = tmp_path / "quantum_device.json"
    first, second = exporter(target), exporter(target)
    record_a = ParamsApplyRecord()
    first.apply("0", outputs(pi_amplitude=0.118), record_a)
    second.apply("1", outputs(qubit_frequency=5.25), ParamsApplyRecord())

    result = first.rollback(record_a)

    assert target.exists()
    assert result.removed_files == ()
    assert result.restored == ("pi_amplitude@q0",)
    document = read_json_document(target)
    source = read_json_document(SOURCE)
    assert document["elements"]["q0"]["rxy"]["amp180"] == source["elements"]["q0"]["rxy"]["amp180"]
    assert document["elements"]["q1"]["clock_freqs"]["f01"] == pytest.approx(5.25e9)


def test_rolling_back_a_created_file_nobody_else_changed_removes_it(tmp_path):
    target = tmp_path / "quantum_device.json"
    record = ParamsApplyRecord()
    exporter(target).apply("0", outputs(pi_amplitude=0.118), record)
    result = exporter(target).rollback(record)
    assert result.removed_files == (str(target),)
    assert not target.exists()
