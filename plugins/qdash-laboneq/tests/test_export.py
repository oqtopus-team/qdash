"""Explicit export of accepted parameters: native serialization, audit, round trip, rollback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from helpers import qpu_document

from qdash.plugin_sdk import ConfigPersistenceCapability, ParamsApplyRecord
from qdash_laboneq.backend import LabOneQExportCapability, PreflightError
from qdash_laboneq.backend.export import ExportError, QpuExporter
from qdash_laboneq.backend.preflight import load_setup, provenance_path
from qdash_laboneq.backend.qpu import load_qpu, parse_qpu

T1 = {"t1": {"value": 31.25, "unit": "μs"}}


def exporter(tmp_path: Path, *, mode: str = "emulation", native_loader=None) -> QpuExporter:
    baseline = load_qpu(qpu_document())
    return QpuExporter(
        tmp_path / "exports",
        baseline=baseline,
        mode=mode,  # ty: ignore[invalid-argument-type]
        resolve_uid=lambda qid: f"q{qid}",
        native_loader=native_loader,
    )


def audit(target: QpuExporter) -> list[dict[str, Any]]:
    return [json.loads(line) for line in target.audit_path.read_text().splitlines()]


def test_the_backend_offers_export_only_with_an_export_dir(make_backend, tmp_path) -> None:
    without = make_backend()
    assert without.create_params_updater() is None
    assert not any(isinstance(c, ConfigPersistenceCapability) for c in without.get_capabilities())

    backend = make_backend(export_dir=str(tmp_path / "exports"))
    [capability] = [
        c for c in backend.get_capabilities() if isinstance(c, ConfigPersistenceCapability)
    ]
    assert isinstance(capability, LabOneQExportCapability)
    assert capability.supports_sync is False
    assert capability.synced_layout() is None
    assert isinstance(capability.create_params_updater("chip"), QpuExporter)


def test_measuring_writes_nothing_back(make_backend, tmp_path) -> None:
    from helpers import execute

    from qdash_laboneq.tasks import ALL_TASKS

    export_dir = tmp_path / "exports"
    backend = make_backend(export_dir=str(export_dir))
    for task_cls in ALL_TASKS:
        execute(task_cls(), backend)
    backend.disconnect()
    assert not export_dir.exists()


def test_an_export_changes_only_the_mapped_fields_and_round_trips(tmp_path) -> None:
    loaded: list[dict[str, Any]] = []

    def native(document):
        loaded.append(document)
        qpu = parse_qpu(json.dumps(document), "native")
        return {uid: dict(element.parameters) for uid, element in qpu.elements.items()}

    target = exporter(tmp_path, native_loader=native)
    changed = target.update("1", {**T1, "ramsey_frequency": {"value": 0.6, "unit": "MHz"}})

    assert changed == {str(target.current_path)}
    written = load_qpu(str(target.current_path))
    t1 = written.element("q1").parameters["ge_T1"]
    assert t1 == pytest.approx(31.25e-6)
    expected = qpu_document()
    expected["__data__"]["quantum_elements"][1]["__data__"]["parameters"]["ge_T1"] = t1
    assert written.document == expected
    assert loaded, "the native loader verified the file"
    [entry] = audit(target)
    assert entry["event"] == "export"
    assert entry["element"] == "q1"
    assert entry["changes"] == {"ge_T1": {"previous": 35e-6, "new": pytest.approx(31.25e-6)}}
    assert entry["version"] == 1
    assert entry["mode"] == "emulation"
    assert entry["native_verified"] is True
    assert entry["sha256_before"] is None
    version = Path(entry["file"])
    assert version.name == "qpu-v0001.json"
    assert json.loads(provenance_path(version).read_text())["mode"] == "emulation"
    assert json.loads(provenance_path(target.current_path).read_text())["version"] == 1
    assert target.verify("1", T1) == {str(target.current_path)}


def test_exports_are_versioned_and_never_overwrite_a_version(tmp_path) -> None:
    target = exporter(tmp_path, mode="hardware")
    target.update("0", T1)
    target.update("0", {"qubit_frequency": {"value": 5.0004, "unit": "GHz"}})
    # An unchanged value writes no new version.
    assert target.update("0", {"qubit_frequency": {"value": 5.0004, "unit": "GHz"}}) == set()
    versions = sorted(
        p.name
        for p in (target.export_dir / "versions").glob("qpu-v*.json")
        if p.suffixes == [".json"]
    )
    assert versions == ["qpu-v0001.json", "qpu-v0002.json"]
    first = load_qpu(str(target.export_dir / "versions" / "qpu-v0001.json"))
    assert first.element("q0").parameters["resonance_frequency_ge"] == 5.0e9
    current = load_qpu(str(target.current_path)).element("q0")
    assert current.parameters["resonance_frequency_ge"] == pytest.approx(5.0004e9)
    assert current.parameters["ge_T1"] == pytest.approx(31.25e-6)
    second = audit(target)[1]
    assert second["sha256_before"] == audit(target)[0]["sha256_after"]


@pytest.mark.parametrize(
    ("outputs", "message"),
    [
        ({"t1": {"value": -1.0, "unit": "μs"}}, "must be positive"),
        ({"pi_amplitude": {"value": 1.4, "unit": "a.u."}}, "\\(0, 1\\]"),
        ({"t1": {"value": float("nan"), "unit": "μs"}}, "finite"),
        ({"t1": {"value": 30.0, "unit": "GHz"}}, "does not convert"),
    ],
)
def test_implausible_or_mismatched_values_are_never_written(tmp_path, outputs, message) -> None:
    target = exporter(tmp_path)
    with pytest.raises(ExportError, match=message):
        target.update("0", outputs)
    assert not target.current_path.exists()


def test_a_failed_round_trip_restores_the_previous_export(tmp_path) -> None:
    good = exporter(tmp_path)
    good.update("0", T1)
    before = good.current_path.read_bytes()

    def lossy(document):
        return {"q0": {"ge_T1": 0.0}, "q1": {}}

    bad = exporter(tmp_path, native_loader=lossy)
    with pytest.raises(ExportError, match="LabOne Q reads"):
        bad.update("0", {"t1": {"value": 20.0, "unit": "μs"}})
    assert bad.current_path.read_bytes() == before
    assert sorted(p.name for p in (bad.export_dir / "versions").glob("*.json")) == [
        "qpu-v0001.json",
        "qpu-v0001.json.provenance.json",
    ]
    assert audit(bad)[-1]["event"] == "verify_failed"


def test_apply_records_undo_and_rollback_restores_untouched_fields(tmp_path) -> None:
    target = exporter(tmp_path)
    record = ParamsApplyRecord()
    assert target.target_files(T1) == {str(target.current_path)}
    target.apply("0", {**T1, "pi_amplitude": {"value": 0.47, "unit": "a.u."}}, record)
    undo = record.files[str(target.current_path)]
    assert undo.existed is False
    assert undo.fields["ge_T1"].previous == 40e-6

    # Someone else changes pi afterwards; the rollback keeps theirs and reports it.
    target.update("0", {"pi_amplitude": {"value": 0.45, "unit": "a.u."}})
    result = target.rollback(record)
    assert result.restored == ("q0.ge_T1",)
    assert result.conflicts == ("q0.ge_drive_amplitude_pi",)
    current = load_qpu(str(target.current_path)).element("q0").parameters
    assert current["ge_T1"] == 40e-6
    assert current["ge_drive_amplitude_pi"] == 0.45
    assert audit(target)[-1]["event"] == "rollback"


def test_rolling_back_the_first_export_removes_it(tmp_path) -> None:
    target = exporter(tmp_path)
    record = ParamsApplyRecord()
    target.apply("0", T1, record)
    result = target.rollback(record)
    assert result.removed_files == (str(target.current_path),)
    assert not target.current_path.exists()


def test_snapshot_and_restore(tmp_path) -> None:
    target = exporter(tmp_path)
    assert target.snapshot("0", {"ramsey_frequency": {"value": 1, "unit": "MHz"}}) == {}
    snapshot = target.snapshot("0", T1)
    assert snapshot == {str(target.current_path): None}
    target.update("0", T1)
    target.restore(snapshot)
    assert not target.current_path.exists()


def test_hardware_refuses_to_load_an_export_from_emulation(make_backend, tmp_path) -> None:
    from helpers import backend_options

    from qdash_laboneq.backend.config import LabOneQBackendOptions

    target = exporter(tmp_path, mode="emulation")
    target.update("0", T1)
    hardware = LabOneQBackendOptions.from_mapping(
        backend_options("hardware", qpu=str(target.current_path))
    )
    with pytest.raises(PreflightError, match="emulation mode"):
        load_setup(hardware)

    from_hardware = exporter(tmp_path / "hw", mode="hardware")
    from_hardware.update("0", T1)
    reloaded = load_setup(
        LabOneQBackendOptions.from_mapping(
            backend_options("hardware", qpu=str(from_hardware.current_path))
        )
    )
    assert reloaded.qpu.element("q0").parameters["ge_T1"] == pytest.approx(31.25e-6)


def test_hardware_never_exports_into_an_emulation_export(make_backend, tmp_path) -> None:
    from helpers import backend_options

    from qdash_laboneq.backend.config import LabOneQBackendOptions

    emulated = exporter(tmp_path, mode="emulation")
    emulated.update("0", {"qubit_frequency": {"value": 5.0004, "unit": "GHz"}})
    before = {path: path.read_bytes() for path in emulated.export_dir.rglob("*") if path.is_file()}
    hardware = exporter(tmp_path, mode="hardware")
    with pytest.raises(ExportError, match="'emulation' mode"):
        hardware.update("1", T1)
    after = {path: path.read_bytes() for path in emulated.export_dir.rglob("*") if path.is_file()}
    assert after == before
    # Nothing a hardware session would load came out of it.
    with pytest.raises(PreflightError, match="emulation mode"):
        load_setup(
            LabOneQBackendOptions.from_mapping(
                backend_options("hardware", qpu=str(hardware.current_path))
            )
        )
    with pytest.raises(ExportError, match="'emulation' mode"):
        hardware.rollback(ParamsApplyRecord(files={str(hardware.current_path): _undo()}))


def test_an_export_of_unknown_origin_is_never_built_on(tmp_path) -> None:
    target = exporter(tmp_path, mode="hardware")
    target.update("0", T1)
    provenance_path(target.current_path).unlink()
    with pytest.raises(ExportError, match="has no provenance"):
        target.update("1", T1)
    # An emulation session refuses a hardware export too, so modes never share a document.
    rebuilt = exporter(tmp_path / "other", mode="hardware")
    rebuilt.update("0", T1)
    with pytest.raises(ExportError, match="'hardware' mode"):
        exporter(tmp_path / "other", mode="emulation").update("1", T1)


def _undo():
    from qdash.plugin_sdk import ParamsFieldUndo, ParamsFileUndo

    return ParamsFileUndo(
        existed=True,
        previous_data={"element": "q1"},
        fields={"ge_T1": ParamsFieldUndo(had_value=True, previous=1e-5, written=3.125e-5)},
    )


def test_the_workflow_exports_a_task_s_accepted_outputs_through_the_capability(
    make_backend, tmp_path
) -> None:
    adapters = pytest.importorskip("qdash.workflow.backends.adapters")
    from helpers import execute

    from qdash_laboneq.tasks import CheckRabi

    backend = make_backend("hardware", export_dir=str(tmp_path / "exports"))
    _, _, post = execute(CheckRabi(), backend)
    assert post.validation_error is None
    updater = adapters.backend_params_updater(backend, "laboneq-chip")
    assert isinstance(updater, QpuExporter)
    # BackendSaver hands the published output models, not plain mappings.
    changed = updater.update("0", dict(post.output_parameters))
    backend.disconnect()

    assert changed == {str(updater.current_path)}
    q0 = load_qpu(str(updater.current_path)).element("q0").parameters
    assert q0["ge_drive_amplitude_pi"] == pytest.approx(
        post.output_parameters["pi_amplitude"].value
    )
    assert q0["ge_drive_amplitude_pi2"] == pytest.approx(
        post.output_parameters["hpi_amplitude"].value
    )
    # rabi_amplitude has no native counterpart and stays in QDash only.
    [entry] = audit(updater)
    assert set(entry["changes"]) == {"ge_drive_amplitude_pi", "ge_drive_amplitude_pi2"}
    assert entry["mode"] == "hardware"
