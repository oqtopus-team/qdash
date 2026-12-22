"""Backend options, the native descriptor and serialized QPU readers, preflight, and unit mapping."""

from __future__ import annotations

import copy
import json
from typing import TYPE_CHECKING

import pytest
import yaml
from helpers import DESCRIPTOR, EXAMPLES, QPU, backend_options, qpu_document

from qdash_laboneq.backend.config import LabOneQBackendOptions
from qdash_laboneq.backend.descriptor import load_descriptor, parse_descriptor
from qdash_laboneq.backend.documents import LabOneQConfigError
from qdash_laboneq.backend.mapping import PARAMETER_MAP, ParameterMappingError, native_changes
from qdash_laboneq.backend.preflight import (
    PreflightError,
    load_setup,
    provenance_path,
    resolve_element_uid,
)
from qdash_laboneq.backend.qpu import TRANSMON_CLASS, load_qpu, parse_qpu

if TYPE_CHECKING:
    from pathlib import Path


def options(**overrides: object) -> LabOneQBackendOptions:
    return LabOneQBackendOptions.from_mapping(backend_options(**overrides))  # ty: ignore[invalid-argument-type]


def test_the_mode_is_required_and_never_defaulted() -> None:
    raw = backend_options()
    del raw["mode"]
    with pytest.raises(LabOneQConfigError, match="mode must be set explicitly"):
        LabOneQBackendOptions.from_mapping(raw)
    with pytest.raises(LabOneQConfigError, match="mode must be set explicitly"):
        options(mode="emulated")


def test_hardware_needs_a_data_server_and_refuses_replay_options() -> None:
    with pytest.raises(LabOneQConfigError, match="server_host"):
        options(mode="hardware", server_host=None)
    for key, value in (("replay_dir", "replays"), ("replay_seed", 3)):
        with pytest.raises(LabOneQConfigError, match="refused in hardware mode"):
            options(mode="hardware", **{key: value})


def test_options_are_validated() -> None:
    with pytest.raises(LabOneQConfigError, match="Unknown laboneq backend_options: host"):
        options(host="x")
    with pytest.raises(LabOneQConfigError, match="lock_scope"):
        options(lock_scope="forever")
    with pytest.raises(LabOneQConfigError, match="server_port"):
        options(server_port=70_000)
    with pytest.raises(LabOneQConfigError, match="run_timeout_s"):
        options(run_timeout_s=float("nan"))
    with pytest.raises(LabOneQConfigError, match="setup_name"):
        options(setup_name="<SETUP_NAME>")
    with pytest.raises(LabOneQConfigError, match="qubit_map"):
        options(qubit_map={"0": ""})
    assert options(server_port="8010").server_port == 8010


def test_setup_keys_separate_emulation_from_hardware() -> None:
    hardware = options(mode="hardware", server_host="ds", server_port=8004)
    emulation = options(mode="emulation")
    assert hardware.setup_key == "ds:8004/test_setup"
    assert emulation.setup_key == "emulation/test_setup"
    assert emulation.bound_server_host == "localhost"
    assert hardware.bound_server_host == "ds"


def test_the_example_descriptor_reads_like_laboneq() -> None:
    descriptor = load_descriptor(str(DESCRIPTOR))
    assert set(descriptor.instruments) == {"device_shfqc", "device_pqsc"}
    assert descriptor.instruments["device_shfqc"].options == "SHFQC/QC6CH"
    assert descriptor.signal_groups == ("q0", "q1")
    assert descriptor.signals["q0/acquire"].kind == "acquire"
    assert descriptor.signals["q1/measure"].ports == ("QACHANNELS/0/OUTPUT",)
    assert descriptor.placeholders() == []
    assert descriptor.serial_problems() == []
    assert descriptor.text == DESCRIPTOR.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({"connections": {}}, "no 'instruments'"),
        ({"instruments": {"OPX": [{"uid": "a", "address": "b"}]}}, "unknown instrument type"),
        ({"instruments": {"SHFQC": [{"uid": "a"}]}}, "need a uid and an address"),
        (
            {
                "instruments": {"SHFQC": [{"uid": "a", "address": "DEV1"}]},
                "connections": {"a": [{"iq_signal": "q0drive", "ports": "SGCHANNELS/0/OUTPUT"}]},
            },
            "'group/line'",
        ),
        (
            {
                "instruments": {"SHFQC": [{"uid": "a", "address": "DEV1"}]},
                "connections": {"a": [{"iq_signal": "q0/drive"}]},
            },
            "names no physical port",
        ),
        (
            {
                "instruments": {"SHFQC": [{"uid": "a", "address": "DEV1"}]},
                "connections": {"a": [{"to": "b", "port": "ZSYNCS/0"}]},
            },
            "unknown instrument 'b'",
        ),
        (
            {
                "instruments": {"SHFQC": [{"uid": "a", "address": "DEV1"}]},
                "connections": {
                    "a": [{"iq_signal": "q0/drive", "port": "X", "ports": ["Y"]}],
                },
            },
            "both port and ports",
        ),
        (
            {"instruments": {"SHFQC": [{"uid": "a", "address": "DEV1"}]}, "wiring": {}},
            "unknown top",
        ),
    ],
)
def test_descriptor_rules(document: dict[str, object], message: str) -> None:
    with pytest.raises(LabOneQConfigError, match=message):
        parse_descriptor(yaml.safe_dump(document), "test")


def test_a_repeated_key_is_an_error_not_an_override() -> None:
    text = DESCRIPTOR.read_text(encoding="utf-8") + "instruments: {}\n"
    with pytest.raises(LabOneQConfigError, match="defines key 'instruments' twice"):
        parse_descriptor(text, "dup")


def test_the_example_qpu_is_a_native_laboneq_serialization() -> None:
    qpu = load_qpu(str(QPU))
    assert qpu.creator.startswith("laboneq ")
    assert list(qpu.elements) == ["q0", "q1"]
    q0 = qpu.require_transmon("q0")
    assert q0.element_class == TRANSMON_CLASS
    assert dict(q0.signals) == {
        "acquire": "q0/acquire",
        "drive": "q0/drive",
        "measure": "q0/measure",
    }
    assert q0.number("resonance_frequency_ge") == 5.0e9
    assert q0.number("readout_range_in") == 10


def test_with_parameters_changes_only_the_named_fields() -> None:
    qpu = load_qpu(str(QPU))
    updated = qpu.with_parameters("q1", {"ge_T1": 12e-6})
    assert updated.element("q1").parameters["ge_T1"] == 12e-6
    original = copy.deepcopy(dict(qpu.document))
    original["__data__"]["quantum_elements"][1]["__data__"]["parameters"]["ge_T1"] = 12e-6
    assert updated.document == original
    assert qpu.element("q1").parameters["ge_T1"] == 35e-6
    with pytest.raises(LabOneQConfigError, match="declares no parameter"):
        qpu.with_parameters("q0", {"not_a_parameter": 1.0})


def test_a_qpu_must_be_a_laboneq_serialization() -> None:
    with pytest.raises(LabOneQConfigError, match="not a QPU serialized"):
        parse_qpu(json.dumps({"qubits": {}}), "x")
    document = qpu_document()
    document["__data__"]["quantum_elements"].append(document["__data__"]["quantum_elements"][0])
    with pytest.raises(LabOneQConfigError, match="defines quantum element q0 twice"):
        parse_qpu(json.dumps(document), "x")
    element = qpu_document()
    element["__data__"]["quantum_elements"][0]["__data__"]["quantum_element_class"] = "x.Coupler"
    with pytest.raises(LabOneQConfigError, match="the tasks drive"):
        parse_qpu(json.dumps(element), "x").require_transmon("q0")


def test_preflight_accepts_the_emulation_example() -> None:
    setup = load_setup(options())
    assert setup.warnings == ()
    assert resolve_element_uid(options(), setup.qpu, "1") == "q1"
    assert resolve_element_uid(options(qubit_map={"7": "q0"}), setup.qpu, "7") == "q0"
    with pytest.raises(LabOneQConfigError, match="qubit_map"):
        resolve_element_uid(options(), setup.qpu, "9")


def test_preflight_lists_every_problem_at_once(tmp_path: Path) -> None:
    document = qpu_document()
    signals = document["__data__"]["quantum_elements"][0]["__data__"]["signals"]
    signals["measure"] = "q0/acquire"
    signals["drive"] = "q9/drive"
    with pytest.raises(PreflightError) as caught:
        load_setup(
            options(
                qpu=document,
                qubit_map={"0": "qx"},
                replay_dir=str(tmp_path / "missing"),
            )
        )
    problems = "\n".join(caught.value.problems)
    assert "signal drive -> q9/drive is not wired" in problems
    assert "measure -> q0/acquire is an acquire connection" in problems
    assert "qubit_map['0'] names 'qx'" in problems
    assert "replay_dir" in problems


def test_hardware_preflight_refuses_the_placeholders_of_the_hardware_example() -> None:
    hardware = EXAMPLES / "hardware"
    with pytest.raises(PreflightError) as caught:
        load_setup(
            options(
                mode="hardware",
                server_host="ds",
                device_setup=str(hardware / "device_setup.yaml"),
                qpu=str(hardware / "qpu.json"),
            )
        )
    assert any("<SHFQC_SERIAL>" in problem for problem in caught.value.problems)
    # The same files are a valid emulation setup once serials are filled in.
    assert load_descriptor(str(hardware / "device_setup.yaml")).placeholders()


def test_hardware_preflight_refuses_a_qpu_exported_from_emulation(qpu_path: Path) -> None:
    provenance_path(qpu_path).write_text(json.dumps({"mode": "emulation"}), encoding="utf-8")
    with pytest.raises(PreflightError, match="exported from a session in emulation mode"):
        load_setup(options(mode="hardware", server_host="ds", qpu=str(qpu_path)))
    # Emulation may load it.
    assert load_setup(options(qpu=str(qpu_path))).qpu.source == str(qpu_path)


def test_unit_mapping_converts_exactly_and_refuses_bad_values() -> None:
    assert PARAMETER_MAP["qubit_frequency"].to_native(5.0004, "GHz") == pytest.approx(5.0004e9)
    assert PARAMETER_MAP["t1"].to_native(25.5, "μs") == pytest.approx(25.5e-6)
    assert PARAMETER_MAP["t1"].to_native(25.5, "us") == pytest.approx(25.5e-6)
    assert PARAMETER_MAP["t1"].to_qdash(2.55e-5) == pytest.approx(25.5)
    assert PARAMETER_MAP["pi_amplitude"].to_native(0.4, "a.u.") == 0.4
    with pytest.raises(ParameterMappingError, match="finite"):
        PARAMETER_MAP["t1"].to_native(float("nan"), "μs")
    with pytest.raises(ParameterMappingError, match="finite"):
        PARAMETER_MAP["t1"].to_native(True, "μs")
    with pytest.raises(ParameterMappingError, match="does not convert"):
        PARAMETER_MAP["qubit_frequency"].to_native(5.0, "μs")
    with pytest.raises(ParameterMappingError, match=r"not 'a\.u\.'"):
        PARAMETER_MAP["pi_amplitude"].to_native(0.4, "V")
    changes = native_changes(
        {
            "qubit_frequency": {"value": 5.1, "unit": "GHz"},
            "ramsey_frequency": {"value": 0.6, "unit": "MHz"},
        }
    )
    assert changes == {"resonance_frequency_ge": ("qubit_frequency", pytest.approx(5.1e9))}


def test_hosts_and_serials_are_normalized_for_the_lock() -> None:
    from qdash_laboneq.backend.config import normalize_device, normalize_host

    assert normalize_host(" DataServer.Lab.Test. ") == "dataserver.lab.test"
    assert normalize_host("[2001:DB8:0:0::1]") == "2001:db8::1"
    assert normalize_host("2001:0db8:0000::0001") == "2001:db8::1"
    assert normalize_host("192.168.1.10") == "192.168.1.10"
    assert normalize_device(" DEV12001 ") == "dev12001"
    upper = options(mode="hardware", server_host="DS", server_port=8004)
    lower = options(mode="hardware", server_host="ds", server_port=8004, setup_name="other")
    assert upper.lock_keys(["DEV1"]) == lower.lock_keys(["dev1"])


def test_a_value_that_overflows_in_the_conversion_is_refused() -> None:
    with pytest.raises(ParameterMappingError, match="out of range"):
        PARAMETER_MAP["qubit_frequency"].to_native(1e308, "GHz")
    with pytest.raises(ParameterMappingError, match="out of range"):
        PARAMETER_MAP["t1"].to_qdash(1e308)
    with pytest.raises(ParameterMappingError, match="out of range"):
        native_changes({"readout_frequency": {"value": 1e308, "unit": "GHz"}})


def test_hardware_preflight_expands_the_qpu_path_before_reading_its_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash_laboneq.backend.export import QpuExporter

    monkeypatch.setenv("HOME", str(tmp_path))
    emulated = QpuExporter(
        tmp_path / "exports",
        baseline=load_qpu(qpu_document()),
        mode="emulation",
        resolve_uid=lambda qid: f"q{qid}",
    )
    emulated.update("0", {"t1": {"value": 31.25, "unit": "μs"}})
    hardware = options(mode="hardware", server_host="ds", qpu="~/exports/qpu.json")
    with pytest.raises(PreflightError, match="emulation mode"):
        load_setup(hardware)


def test_a_new_export_dir_needs_only_a_writable_existing_ancestor(tmp_path: Path) -> None:
    nested = tmp_path / "exports" / "laboneq" / "lab"
    load_setup(options(export_dir=str(nested)))
    assert not (tmp_path / "exports").exists()

    a_file = tmp_path / "a-file"
    a_file.write_text("")
    for export_dir in (a_file, a_file / "sub" / "dir"):
        with pytest.raises(PreflightError, match="not a writable directory"):
            load_setup(options(export_dir=str(export_dir)))
