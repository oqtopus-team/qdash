"""Backend options, native configuration loading, target mapping, and the preflight."""

from __future__ import annotations

import json

import pytest
from conftest import DUMMY_DIR, HARDWARE_DIR, hardware_documents

from qdash_qblox.backend.config import (
    NativeConfig,
    NativeConfigError,
    QbloxBackendOptions,
    canonical_address,
    load_native_config,
    preflight_problems,
    read_json_document,
    require_preflight,
    resolve_element_name,
)


def options(**overrides):
    base = {
        "mode": "dummy",
        "hardware_config": str(DUMMY_DIR / "hardware_config.json"),
        "quantum_device": str(DUMMY_DIR / "quantum_device.json"),
    }
    base.update(overrides)
    return QbloxBackendOptions.from_mapping(base)


def native(mode="dummy", ip=None):
    if mode == "dummy":
        return load_native_config(options())
    hardware, device = hardware_documents(ip)
    return NativeConfig(hardware_config=hardware, quantum_device=device)


def test_mode_must_be_chosen_explicitly():
    with pytest.raises(ValueError, match="mode must be set explicitly"):
        QbloxBackendOptions.from_mapping({"hardware_config": "a.json", "quantum_device": "b.json"})
    with pytest.raises(ValueError, match="mode must be set explicitly"):
        options(mode="simulation")


@pytest.mark.parametrize(("key", "value"), [("replay_dir", "replay-data"), ("dummy_cluster", True)])
def test_hardware_mode_refuses_every_replay_setting(key, value):
    with pytest.raises(ValueError, match="apply only to mode 'dummy'"):
        options(mode="hardware", **{key: value})


def test_hardware_mode_accepts_dummy_cluster_false_which_asks_for_nothing_dummy():
    # One deployment file carries dummy_cluster for both modes; false never enables replay.
    assert options(mode="hardware", dummy_cluster=False).mode == "hardware"
    with pytest.raises(TypeError, match="dummy_cluster"):
        options(mode="hardware", dummy_cluster="false")


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"unknown": 1}, "Unknown qblox backend_options"),
        ({"hardware_config": 3}, "hardware_config must be"),
        ({"quantum_device": ""}, "quantum_device must be"),
        ({"lock_scope": "forever"}, "lock_scope"),
        ({"lock_timeout_s": 0}, "positive number"),
        ({"result_timeout_s": float("nan")}, "positive number"),
        ({"qubit_map": {"0": ""}}, "qubit_map"),
        ({"device_element_modules": "a.b"}, "list of modules"),
        ({"device_element_modules": ["not a module"]}, "not a module path"),
        ({"dummy_cluster": "yes"}, "true or false"),
    ],
)
def test_invalid_options_are_rejected(overrides, message):
    with pytest.raises((ValueError, TypeError), match=message):
        options(**overrides)


def test_defaults():
    parsed = options()
    assert parsed.mode == "dummy"
    assert parsed.dummy_cluster is True
    assert parsed.lock_scope == "execution"
    assert parsed.quantum_device_export is None
    assert parsed.device_element_modules == (
        "qblox_applications.qblox_scheduler.superconducting.transmon",
    )


def test_the_shipped_templates_load_and_keep_nan_fields():
    config = native()
    assert config.element_names == ("q0", "q1")
    [cluster] = config.clusters()
    assert cluster.ip is None
    assert dict(cluster.modules) == {2: "QCM_RF", 4: "QRM_RF"}
    assert config.element_number("q0", "clock_freqs.f01") == 5.1e9
    # f12 is NaN in the native file and is reported as missing, never as a number.
    assert config.element_number("q0", "clock_freqs.f12") is None
    assert config.connected_ports() >= {"q0:mw", "q1:mw", "q0:res", "q1:res"}


def test_duplicate_keys_in_a_native_file_are_an_error(tmp_path):
    path = tmp_path / "hw.json"
    path.write_text('{"config_type": "a", "config_type": "b"}', encoding="utf-8")
    with pytest.raises(NativeConfigError, match="Duplicate key"):
        read_json_document(path)


def test_unreadable_files_name_themselves(tmp_path):
    with pytest.raises(NativeConfigError, match="Cannot read"):
        load_native_config(options(hardware_config=str(tmp_path / "missing.json")))
    (tmp_path / "bad.json").write_text("[1]", encoding="utf-8")
    with pytest.raises(NativeConfigError, match="JSON object"):
        load_native_config(options(quantum_device=str(tmp_path / "bad.json")))


def test_inline_documents_are_copied():
    hardware, device = hardware_documents()
    config = load_native_config(options(hardware_config=hardware, quantum_device=device))
    hardware["hardware_description"]["cluster0"]["ip"] = "changed"
    assert config.clusters()[0].ip == "192.0.2.10"


@pytest.mark.parametrize(
    ("qid", "qubit_map", "element"),
    [("0", {}, "q0"), ("1", {}, "q1"), ("q1", {}, "q1"), ("7", {"7": "q0"}, "q0")],
)
def test_targets_map_to_device_elements(qid, qubit_map, element):
    config = native()
    assert resolve_element_name(options(qubit_map=qubit_map), config, qid) == element


def test_an_unmapped_target_is_an_error():
    with pytest.raises(NativeConfigError, match="'q5'"):
        resolve_element_name(options(), native(), "5")


def test_the_dummy_template_passes_the_dummy_preflight():
    assert preflight_problems(native(), "dummy") == []


def test_the_hardware_template_fails_until_its_placeholder_is_replaced():
    template = NativeConfig(
        hardware_config=read_json_document(HARDWARE_DIR / "hardware_config.json"),
        quantum_device=read_json_document(HARDWARE_DIR / "quantum_device.json"),
    )
    [problem] = preflight_problems(template, "hardware")
    assert "placeholder" in problem
    assert preflight_problems(native("hardware", ip="192.0.2.10"), "hardware") == []


def test_hardware_mode_needs_an_address_and_never_falls_back():
    [problem] = preflight_problems(native("hardware", ip=None), "hardware")
    assert "never falls back to a dummy Cluster" in problem
    # The same configuration is fine for the dummy mode, which never connects.
    assert preflight_problems(native("hardware", ip=None), "dummy") == []


def _mutated(mutate):
    hardware, device = hardware_documents()
    mutate(hardware, device)
    return NativeConfig(hardware_config=hardware, quantum_device=device)


@pytest.mark.parametrize(
    ("mutate", "fragment"),
    [
        (lambda h, d: h.update(config_type="Other"), "config_type"),
        (
            lambda h, d: h["hardware_description"]["cluster0"].update(modules={}),
            "must list each slot",
        ),
        (
            lambda h, d: h["hardware_description"]["cluster0"]["modules"].update(
                {"4": {"instrument_type": "QRM_XX"}}
            ),
            "QRM_XX",
        ),
        (
            lambda h, d: h["hardware_description"]["cluster0"]["modules"].update(
                {"21": {"instrument_type": "QCM"}}
            ),
            "outside 1..20",
        ),
        (
            lambda h, d: h["connectivity"]["graph"].append(
                ["cluster0.module9.complex_output_0", "q9:mw"]
            ),
            "declares no module in slot 9",
        ),
        (lambda h, d: d["elements"]["q0"]["clock_freqs"].update(f01=-1.0), "must be positive"),
        (lambda h, d: d["elements"]["q0"]["rxy"].pop("amp180"), "rxy.amp180"),
        (lambda h, d: d["elements"]["q0"].pop("element_type"), "element_type"),
        (
            lambda h, d: h["connectivity"].update(
                graph=[g for g in h["connectivity"]["graph"] if g[1] != "q0:mw"]
            ),
            "'q0:mw'",
        ),
    ],
)
def test_the_preflight_finds_each_problem(mutate, fragment):
    problems = preflight_problems(_mutated(mutate), "hardware", ["q0"])
    assert any(fragment in problem for problem in problems), problems


def test_require_preflight_lists_every_problem():
    def mutate(hardware, device):
        hardware["hardware_description"]["cluster0"]["ip"] = None
        device["elements"]["q0"]["clock_freqs"]["readout"] = float("nan")

    with pytest.raises(NativeConfigError) as raised:
        require_preflight(_mutated(mutate), "hardware", ["q0"])
    assert len(raised.value.problems) == 2
    assert "hardware-mode preflight" in str(raised.value)


def test_missing_document_sections_are_reported():
    hardware, device = hardware_documents()
    with pytest.raises(NativeConfigError, match="hardware_description"):
        NativeConfig(hardware_config={}, quantum_device=device)
    with pytest.raises(NativeConfigError, match="elements"):
        NativeConfig(hardware_config=hardware, quantum_device={"elements": {}})


def test_the_shipped_files_are_native_json_without_qdash_fields():
    for directory in (DUMMY_DIR, HARDWARE_DIR):
        hardware = json.loads((directory / "hardware_config.json").read_text(encoding="utf-8"))
        assert set(hardware) == {
            "config_type",
            "hardware_description",
            "hardware_options",
            "connectivity",
        }
        device = read_json_document(directory / "quantum_device.json")
        assert {e["element_type"] for e in device["elements"].values()} == {"BasicTransmonElement"}


@pytest.mark.parametrize(
    ("spellings", "key"),
    [
        (
            ["192.0.2.10", " 192.0.2.10 ", "ip://192.0.2.10", "192.0.2.10/4", "ip://192.0.2.10/12"],
            "ip-192.0.2.10",
        ),
        (
            ["2001:DB8::0:1", "ip://2001:db8:0:0:0:0:0:1", "2001:db8::1/3"],
            "ip-2001:db8::1",
        ),
        (
            ["Cluster-A.lab.", "cluster-a.lab", "ip://cluster-a.lab", "pnp://Cluster-A.lab/2"],
            "host-cluster-a.lab",
        ),
    ],
)
def test_every_spelling_of_a_cluster_address_is_one_lock_key(spellings, key):
    assert {canonical_address(spelling) for spelling in spellings} == {key}


@pytest.mark.parametrize("ip", ["ip://192.0.2.10", "192.0.2.10/4", "ip://192.0.2.10/2"])
def test_configurations_naming_one_cluster_differently_share_its_lock(ip):
    plain = native("hardware", ip="192.0.2.10")
    other = native("hardware", ip=ip)
    assert other.lock_keys("hardware") == plain.lock_keys("hardware") == ("ip-192.0.2.10",)


def test_an_address_with_an_unknown_protocol_prefix_fails_the_preflight():
    problems = preflight_problems(native("hardware", ip="tcp://192.0.2.10"), "hardware", ())
    assert any("protocol prefix" in problem for problem in problems), problems
    assert not any(
        "protocol prefix" in problem
        for problem in preflight_problems(native("hardware", ip="ip://192.0.2.10"), "hardware", ())
    )


def test_an_edge_between_device_ports_wires_neither_to_a_module():
    def rewire(hardware, device):
        graph = hardware["connectivity"]["graph"]
        graph[:] = [edge for edge in graph if edge[1] != "q0:mw"]
        graph.append(["unwired:port", "q0:mw"])

    config = _mutated(rewire)
    assert "q0:mw" not in config.connected_ports()
    problems = preflight_problems(config, "hardware", ["q0"])
    assert any("'q0:mw'" in problem for problem in problems), problems


def test_a_port_wired_only_to_an_undeclared_module_is_not_wired():
    def rewire(hardware, device):
        graph = hardware["connectivity"]["graph"]
        graph[:] = [edge for edge in graph if edge[1] != "q0:mw"]
        graph.append(["cluster0.module9.complex_output_0", "q0:mw"])

    assert "q0:mw" not in _mutated(rewire).connected_ports()


def test_shared_readout_fan_out_and_paths_through_other_instruments_are_wired():
    def rewire(hardware, device):
        graph = hardware["connectivity"]["graph"]
        graph[:] = [edge for edge in graph if edge[1] != "q1:mw"]
        # An IQ mixer between the module and the port, written in either direction.
        graph.append(["cluster0.module2.complex_output_1", "iq_mixer_lo1.if"])
        graph.append(["lo1.output", "iq_mixer_lo1.lo"])
        graph.append(["q1:mw", "iq_mixer_lo1.rf"])

    config = _mutated(rewire)
    assert {"q0:mw", "q1:mw", "q0:res", "q1:res"} <= config.connected_ports()
    assert preflight_problems(config, "hardware", ["q0", "q1"]) == []
