"""Backend options, the QuAM state and wiring loader, and qid to QuAM qubit resolution."""

from __future__ import annotations

import json

import pytest
from conftest import QUAM_STATE, QUAM_WIRING

from qdash_qm.backend.config import (
    ClusterTarget,
    QMBackendOptions,
    QuamState,
    QuamStateError,
    load_quam_state,
    resolve_cluster_target,
    resolve_qubit_name,
)


def test_options_default_to_execution_scoped_in_process_locking():
    options = QMBackendOptions.from_mapping({})
    assert options == QMBackendOptions()
    assert options.lock_scope == "execution"
    assert options.lock_dir is None
    assert options.lock_timeout_s == 600.0
    assert options.queue_timeout_s == 600.0
    assert options.configured_target.key == "unset-host/default"


def test_options_are_read_from_backend_options():
    options = QMBackendOptions.from_mapping(
        {
            "host": "qm.lab",
            "port": 9510,
            "cluster_name": "c1",
            "quam_state": "/state",
            "quam_wiring": {"wiring": {}},
            "quam_root_class": "my_lab.quam:Machine",
            "qubit_map": {"0": "qA1", 1: "qA2"},
            "lock_scope": "session",
            "lock_dir": "/shared/locks",
            "lock_timeout_s": 30,
            "queue_timeout_s": 12.5,
            "result_timeout_s": 60,
            "poll_interval_s": 0.5,
        }
    )
    assert options.configured_target.key == "qm.lab:9510/c1"
    assert options.qubit_map == {"0": "qA1", "1": "qA2"}
    assert options.lock_scope == "session"
    assert options.lock_timeout_s == 30.0
    assert options.queue_timeout_s == 12.5
    assert options.quam_wiring == {"wiring": {}}


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"unknown": 1}, "Unknown qm backend_options: unknown"),
        ({"lock_scope": "forever"}, "lock_scope"),
        ({"port": True}, "port"),
        ({"port": 70000}, "port"),
        ({"lock_timeout_s": 0}, "lock_timeout_s"),
        ({"queue_timeout_s": float("nan")}, "queue_timeout_s"),
        ({"result_timeout_s": True}, "result_timeout_s"),
        ({"host": ""}, "host"),
        ({"quam_state": 3}, "quam_state"),
        ({"quam_root_class": "no_colon"}, "quam_root_class"),
        ({"qubit_map": ["q0"]}, "qubit_map"),
        ({"qubit_map": {"0": ""}}, "qubit_map"),
    ],
)
def test_invalid_options_are_rejected(options, message):
    with pytest.raises(ValueError, match=message):
        QMBackendOptions.from_mapping(options)


def test_inline_state_and_wiring_merge():
    state = load_quam_state(QMBackendOptions(quam_state=QUAM_STATE, quam_wiring=QUAM_WIRING))
    assert state.qubit_names == ("q0", "q1")
    assert state.document["network"]["host"] == "127.0.0.1"
    assert state.root_class == QUAM_STATE["__class__"]
    assert state.source == "<inline> + <inline>"


def test_a_quam_directory_merges_its_json_files(tmp_path):
    (tmp_path / "state.json").write_text(json.dumps(QUAM_STATE))
    (tmp_path / "wiring.json").write_text(json.dumps(QUAM_WIRING))
    state = load_quam_state(QMBackendOptions(quam_state=str(tmp_path)))
    assert set(state.document) == {"__class__", "qubits", "wiring", "network"}


def test_a_yaml_state_file_loads(tmp_path):
    import yaml

    path = tmp_path / "state.yaml"
    path.write_text(yaml.safe_dump(QUAM_STATE))
    wiring = tmp_path / "wiring.json"
    wiring.write_text(json.dumps(QUAM_WIRING))
    state = load_quam_state(QMBackendOptions(quam_state=str(path), quam_wiring=str(wiring)))
    assert state.qubit_names == ("q0", "q1")
    assert "network" in state.document


def test_the_document_is_read_only():
    state = load_quam_state(QMBackendOptions(quam_state=QUAM_STATE))
    with pytest.raises(TypeError):
        state.document["qubits"] = {}  # ty: ignore[invalid-assignment]


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("missing.json", None, "does not exist"),
        ("state.txt", "{}", "must be .json"),
        ("state.json", "{not json", "not valid JSON"),
        ("state.yaml", "a: [1,", "not valid YAML"),
        ("state.json", "[1]", "mapping at the top level"),
        ("state.json", "{}", "no 'qubits' mapping"),
    ],
)
def test_unreadable_states_fail_with_a_clear_message(tmp_path, name, content, message):
    path = tmp_path / name
    if content is not None:
        path.write_text(content)
    with pytest.raises(QuamStateError, match=message):
        load_quam_state(QMBackendOptions(quam_state=str(path)))


def test_an_empty_state_directory_is_rejected(tmp_path):
    with pytest.raises(QuamStateError, match=r"holds no \.json files"):
        load_quam_state(QMBackendOptions(quam_state=str(tmp_path)))


def test_a_key_defined_twice_is_an_error():
    with pytest.raises(QuamStateError, match="'qubits' is defined in both"):
        load_quam_state(QMBackendOptions(quam_state=QUAM_STATE, quam_wiring=QUAM_STATE))


def test_conflicting_root_classes_are_an_error():
    other = {"__class__": "other.Root", "wiring": {}}
    with pytest.raises(QuamStateError, match="different root classes"):
        load_quam_state(QMBackendOptions(quam_state=QUAM_STATE, quam_wiring=other))


def test_no_state_configured_names_the_option():
    with pytest.raises(QuamStateError, match=r"backend_options\.quam_state"):
        load_quam_state(QMBackendOptions())


def test_a_qubit_must_have_xy_and_resonator_channels():
    state = QuamState(document={"qubits": {"q0": {"xy": {}}}}, source="<test>")
    with pytest.raises(QuamStateError, match="no resonator channel"):
        state.require_qubit("q0")
    with pytest.raises(QuamStateError, match="has no qubit 'q9'"):
        state.require_qubit("q9")


def test_qids_resolve_through_the_map_the_q_prefix_or_by_name():
    state = QuamState(document={"qubits": {"q0": {}, "qA1": {}, "q3": {}}}, source="<test>")
    mapped = QMBackendOptions(qubit_map={"3": "qA1"})
    assert resolve_qubit_name(mapped, state, "3") == "qA1"
    assert resolve_qubit_name(QMBackendOptions(), state, "0") == "q0"
    assert resolve_qubit_name(QMBackendOptions(), state, "qA1") == "qA1"
    with pytest.raises(QuamStateError, match="qid '7' has no QuAM qubit"):
        resolve_qubit_name(QMBackendOptions(), state, "7")


def _state(network: object) -> QuamState:
    return QuamState(document={"qubits": {"q0": {}}, "network": network}, source="<test>")


def test_the_cluster_target_takes_each_option_else_the_quam_network():
    state = _state({"host": "qm.lab", "port": 9510, "cluster_name": "c1"})
    assert resolve_cluster_target(QMBackendOptions(), state) == ClusterTarget(
        host="qm.lab", port=9510, cluster_name="c1"
    )
    # Options and network describing the same cluster resolve to the same lock key.
    explicit = QMBackendOptions(host="qm.lab", port=9510, cluster_name="c1")
    no_network = QuamState(document={"qubits": {"q0": {}}}, source="<test>")
    assert (
        resolve_cluster_target(explicit, no_network).key
        == resolve_cluster_target(QMBackendOptions(), state).key
        == "qm.lab:9510/c1"
    )
    # Each option overrides only its own network value.
    mixed = resolve_cluster_target(QMBackendOptions(cluster_name="c2"), state)
    assert mixed == ClusterTarget(host="qm.lab", port=9510, cluster_name="c2")


@pytest.mark.parametrize(
    ("network", "message"),
    [
        (["qm.lab"], "'network' must be a mapping"),
        ({"host": 3}, "network.host"),
        ({"host": "qm", "port": True}, "network.port"),
        ({"host": "qm", "port": 0}, "network.port"),
        ({"host": "qm", "cluster_name": ""}, "network.cluster_name"),
    ],
)
def test_a_malformed_quam_network_is_rejected(network, message):
    with pytest.raises(QuamStateError, match=message):
        resolve_cluster_target(QMBackendOptions(), _state(network))


def test_options_override_a_malformed_network_value():
    target = resolve_cluster_target(QMBackendOptions(host="qm.lab"), _state({"host": 3}))
    assert target.host == "qm.lab"


@pytest.mark.parametrize(
    ("name", "content", "key"),
    [
        ("state.json", '{"qubits": {"q0": {}}, "qubits": {"q1": {}}}', "qubits"),
        ("state.json", '{"qubits": {"q0": {"xy": {}, "xy": {"a": 1}}}}', "xy"),
        ("state.yaml", "qubits:\n  q0: {}\nqubits:\n  q1: {}\n", "qubits"),
        ("state.yaml", "qubits:\n  q0:\n    xy: {}\n    xy: {a: 1}\n", "xy"),
    ],
    ids=["json-top", "json-nested", "yaml-top", "yaml-nested"],
)
def test_a_key_repeated_inside_one_file_is_rejected(tmp_path, name, content, key):
    path = tmp_path / name
    path.write_text(content)
    with pytest.raises(QuamStateError, match=f"defines key '{key}' twice"):
        load_quam_state(QMBackendOptions(quam_state=str(path)))


def test_a_repeated_key_in_a_state_directory_file_is_rejected(tmp_path):
    (tmp_path / "state.json").write_text('{"qubits": {"q0": {}}, "qubits": {}}')
    with pytest.raises(QuamStateError, match="defines key 'qubits' twice"):
        load_quam_state(QMBackendOptions(quam_state=str(tmp_path)))


def test_yaml_merge_keys_may_still_be_overridden(tmp_path):
    path = tmp_path / "state.yaml"
    path.write_text(
        "base: &base {length: 40, amplitude: 0.1}\n"
        "qubits:\n  q0:\n    xy: {<<: *base, amplitude: 0.2}\n"
    )
    state = load_quam_state(QMBackendOptions(quam_state=str(path)))
    assert state.document["qubits"]["q0"]["xy"] == {"length": 40, "amplitude": 0.2}


@pytest.mark.parametrize(
    ("content", "key"),
    [
        ("qubits:\n  q0:\n    <<: {xy: {a: 1}, xy: {a: 2}}\n    resonator: {}\n", "xy"),
        (
            "a: &a {xy: {}, xy: {b: 1}}\nb: &b {resonator: {}}\nqubits:\n  q0:\n    <<: [*b, *a]\n",
            "xy",
        ),
        ("qubits:\n  q0:\n    <<: [{resonator: {}}, {xy: 1, xy: 2}]\n", "xy"),
        ("qubits:\n  q0:\n    <<: {<<: {xy: 1, xy: 2}, resonator: {}}\n", "xy"),
    ],
    ids=["inline", "sequence-of-aliases", "sequence-inline", "nested-merge"],
)
def test_a_key_repeated_inside_a_yaml_merge_source_is_rejected(tmp_path, content, key):
    path = tmp_path / "state.yaml"
    path.write_text(content)
    with pytest.raises(QuamStateError, match=f"defines key '{key}' twice"):
        load_quam_state(QMBackendOptions(quam_state=str(path)))


def test_merge_sources_may_share_keys_and_be_overridden(tmp_path):
    path = tmp_path / "state.yaml"
    path.write_text(
        "a: &a {xy: {length: 40}, resonator: {}}\n"
        "b: &b {xy: {length: 20}}\n"
        "qubits:\n  q0:\n    <<: [*b, *a]\n    resonator: {length: 1000}\n"
    )
    q0 = load_quam_state(QMBackendOptions(quam_state=str(path))).document["qubits"]["q0"]
    # The first source wins a shared key, and an explicit key overrides an inherited one.
    assert q0 == {"xy": {"length": 20}, "resonator": {"length": 1000}}


def test_an_aliased_anchor_that_overrides_a_merged_key_loads(tmp_path):
    # PyYAML flattens &base when it builds it; the later *base must not be rechecked in its
    # flattened form, where the inherited xy and the overriding xy look like two explicit keys.
    path = tmp_path / "state.yaml"
    path.write_text(
        "base: &base {<<: {xy: {a: 1}, resonator: {}}, xy: {a: 2}}\nqubits:\n  q0: {<<: *base}\n"
    )
    q0 = load_quam_state(QMBackendOptions(quam_state=str(path))).document["qubits"]["q0"]
    assert q0["xy"] == {"a": 2}
    assert q0["resonator"] == {}


def test_a_duplicate_in_an_anchor_is_caught_even_when_aliased_later(tmp_path):
    path = tmp_path / "state.yaml"
    path.write_text("base: &base {xy: 1, xy: 2}\nqubits:\n  q0: {<<: *base}\n")
    with pytest.raises(QuamStateError, match="defines key 'xy' twice"):
        load_quam_state(QMBackendOptions(quam_state=str(path)))


def test_yaml_loading_stays_safe(tmp_path):
    path = tmp_path / "state.yaml"
    path.write_text("qubits: !!python/object/apply:os.system ['true']\n")
    with pytest.raises(QuamStateError, match="not valid YAML"):
        load_quam_state(QMBackendOptions(quam_state=str(path)))
