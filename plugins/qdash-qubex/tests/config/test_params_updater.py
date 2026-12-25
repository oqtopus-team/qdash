"""Verified YAML application, rollback, and exclusion of concurrent writers."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from filelock import FileLock, Timeout
from ruamel.yaml import YAML

from qdash.plugin_sdk import ParameterModel, ParamsApplyRecord
from qdash_qubex.config.params_updater import YamlParamsUpdater


@pytest.fixture
def updater(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings",
        lambda: {
            "params_updater": {
                "parameter_file_map": {"frequency": "frequency.yaml"},
                "extra_file_map": {"frequency": ["control.yaml"]},
            }
        },
    )
    for name in ("frequency.yaml", "control.yaml"):
        (tmp_path / name).write_text("# preserve me\ndata:\n  Q04: 4.0 # measured\n  Q05: null\n")
    return YamlParamsUpdater(tmp_path, "Q04")


def test_apply_uses_both_maps_and_preserves_yaml(updater, tmp_path):
    with updater.applied("4", {"frequency": {"value": 5.0}, "quality": {"value": 3}}):
        for name in ("frequency.yaml", "control.yaml"):
            content = (tmp_path / name).read_text()
            assert "# preserve me" in content
            assert "# measured" in content
            assert YAML().load(content)["data"] == {"Q04": 5.0, "Q05": None}


def test_db_failure_restores_all_files_byte_for_byte(updater, tmp_path):
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.yaml")}

    def commit_fails():
        with updater.applied("4", {"frequency": {"value": 5.0}}):
            raise RuntimeError("DB failed")

    with pytest.raises(RuntimeError, match="DB failed"):
        commit_fails()
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.yaml")} == before


@pytest.mark.parametrize("missing", [False, True])
def test_partial_write_failure_restores_all_files(updater, tmp_path, monkeypatch, missing):
    if missing:
        (tmp_path / "control.yaml").unlink()
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.yaml")}
    original = updater._update_yaml

    def fail_second(path, label, value, **kwargs):
        if path.name == "frequency.yaml":
            raise OSError("disk full")
        return original(path, label, value)

    monkeypatch.setattr(updater, "_update_yaml", fail_second)
    with (
        pytest.raises(OSError, match="disk full"),
        updater.applied("4", {"frequency": {"value": 5.0}}),
    ):
        pytest.fail("DB commit must not be reached")
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.yaml")} == before


def test_verification_failure_rolls_back(updater, tmp_path, monkeypatch):
    before = (tmp_path / "frequency.yaml").read_bytes()
    monkeypatch.setattr(updater, "_update_yaml", lambda *args, **kwargs: False)
    with (
        pytest.raises(ValueError, match="verification failed"),
        updater.applied("4", {"frequency": {"value": 5.0}}),
    ):
        pytest.fail("DB commit must not be reached")
    assert (tmp_path / "frequency.yaml").read_bytes() == before


@pytest.mark.parametrize("missing", [("control.yaml",), ("frequency.yaml", "control.yaml")])
def test_missing_mapped_files_are_created_and_verified(updater, tmp_path, missing):
    for name in missing:
        (tmp_path / name).unlink()
    with updater.applied("4", {"frequency": {"value": 5.0}}):
        for name in missing:
            assert YAML().load((tmp_path / name).read_text()) == {"data": {"Q04": 5.0}}
    assert updater.verify("4", {"frequency": {"value": 5.0}}) == {
        "frequency.yaml",
        "control.yaml",
    }


def test_rollback_removes_new_files_and_restores_existing_files(updater, tmp_path):
    new_file = tmp_path / "control.yaml"
    new_file.unlink()
    original = (tmp_path / "frequency.yaml").read_bytes()

    def commit_fails():
        with updater.applied("4", {"frequency": {"value": 5.0}}):
            assert new_file.exists()
            raise RuntimeError("DB failed")

    with pytest.raises(RuntimeError, match="DB failed"):
        commit_fails()
    assert not new_file.exists()
    assert (tmp_path / "frequency.yaml").read_bytes() == original


def test_snapshot_distinguishes_empty_and_missing_files(updater, tmp_path):
    (tmp_path / "control.yaml").unlink()
    (tmp_path / "frequency.yaml").write_bytes(b"")
    snapshot = updater.snapshot("4", {"frequency": {"value": 5.0}})
    assert snapshot == {"control.yaml": None, "frequency.yaml": b""}
    updater.update("4", {"frequency": {"value": 5.0}})
    updater.restore(snapshot)
    updater.restore(snapshot)
    assert not (tmp_path / "control.yaml").exists()
    assert (tmp_path / "frequency.yaml").read_bytes() == b""


def test_workflow_update_creates_missing_files_without_snapshot(updater, tmp_path):
    for path in tmp_path.glob("*.yaml"):
        path.unlink()
    assert updater.update("4", {"frequency": {"value": 5.0}}) == {
        "frequency.yaml",
        "control.yaml",
    }
    assert updater.verify("4", {"frequency": {"value": 5.0}}) == {
        "frequency.yaml",
        "control.yaml",
    }


def test_unmapped_values_do_not_create_files(updater, tmp_path):
    assert updater.update("4", {"unmapped": {"value": 5.0}}) == set()
    assert not (tmp_path / "unmapped.yaml").exists()


def test_unchanged_yaml_is_still_verified(updater):
    with updater.applied("4", {"frequency": {"value": 4.0}}):
        pass


def test_unmapped_values_do_not_need_files():
    with YamlParamsUpdater().applied("4", {"unmapped_diagnostic": {"value": 3}}):
        pass


@pytest.mark.parametrize("value", [None, float("nan"), float("inf")])
def test_invalid_mapped_values_cannot_commit(updater, value):
    with (
        pytest.raises(ValueError, match="finite YAML value"),
        updater.applied("4", {"frequency": {"value": value}}),
    ):
        pytest.fail("DB commit must not be reached")


def test_all_file_locks_held_until_db_commit_finishes(updater, tmp_path):
    def try_lock(path: Path) -> None:
        with pytest.raises(Timeout), FileLock(path, timeout=0):
            pytest.fail("Another writer entered during DB commit")

    with ThreadPoolExecutor() as executor, updater.applied("4", {"frequency": {"value": 5.0}}):
        for name in ("frequency.yaml.lock", "control.yaml.lock"):
            executor.submit(try_lock, tmp_path / name).result(timeout=2)
    with FileLock(tmp_path / "frequency.yaml.lock", timeout=0):
        pass


def test_extra_only_mapping_is_updated(updater, tmp_path):
    updater._param_file_map = {}
    with updater.applied("4", {"frequency": {"value": 5.0}}):
        assert YAML().load((tmp_path / "control.yaml").read_text())["data"]["Q04"] == 5.0
        assert YAML().load((tmp_path / "frequency.yaml").read_text())["data"]["Q04"] == 4.0


def test_rollback_failure_is_explicit(updater, monkeypatch):
    def fail_restore(snapshot):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(updater, "restore", fail_restore)
    with (
        pytest.raises(RuntimeError, match="YAML rollback failed"),
        updater.applied("4", {"frequency": {"value": 5.0}}),
    ):
        raise RuntimeError("DB failed")


def test_mux_files_are_keyed_by_mux_index_with_integer_values(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings",
        lambda: {
            "params_updater": {
                "parameter_file_map": {
                    "capture_delay": "capture_delay.yaml",
                    "capture_delay_word": "capture_delay_word.yaml",
                },
                "mux_file_names": ["capture_delay.yaml", "capture_delay_word.yaml"],
            }
        },
    )
    (tmp_path / "capture_delay.yaml").write_text(
        "meta:\n  unit: ndelay\ndata:\n  # MUX\n  0: 7\n  2: 8\n"
    )
    updater = YamlParamsUpdater(tmp_path, "Q05")

    with updater.applied(
        "5",
        {
            "capture_delay": {"value": 9.0, "unit": "ndelay"},
            "capture_delay_word": {"value": 4, "unit": "word"},
        },
    ):
        pass

    delay = YAML().load((tmp_path / "capture_delay.yaml").read_text())
    word = YAML().load((tmp_path / "capture_delay_word.yaml").read_text())
    assert dict(delay["data"]) == {0: 7, 1: 9, 2: 8}
    assert list(delay["data"]) == [0, 1, 2]
    assert isinstance(delay["data"][1], int)
    assert dict(word["data"]) == {1: 4}
    # Qubex rejects capture delay files without meta.unit, so a new file declares it.
    assert word["meta"]["unit"] == "word"
    assert list(word) == ["meta", "data"]
    assert delay["meta"]["unit"] == "ndelay"
    assert "# MUX" in (tmp_path / "capture_delay.yaml").read_text()


def _repo_params_updater_settings() -> dict[str, Any]:
    root = Path(__file__).resolve().parents[4]
    settings = YAML(typ="safe").load((root / "config" / "app" / "workflow.yaml").read_text())
    return {"params_updater": settings["params_updater"]}


def test_quel3_capture_delay_ns_writes_capture_delay_yaml_in_ns(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings", _repo_params_updater_settings
    )
    (tmp_path / "capture_delay.yaml").write_text("meta:\n  unit: ns\ndata:\n  0: 640.0\n")
    updater = YamlParamsUpdater(tmp_path, "Q05")

    assert updater.update("5", {"capture_delay_ns": {"value": 704.0, "unit": "ns"}}) == {
        "capture_delay.yaml"
    }

    delay = YAML().load((tmp_path / "capture_delay.yaml").read_text())
    assert delay["meta"]["unit"] == "ns"
    assert dict(delay["data"]) == {0: 640.0, 1: 704.0}
    assert not (tmp_path / "capture_delay_word.yaml").exists()


def test_quel3_capture_delay_ns_refuses_a_quel1_capture_delay_file(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings", _repo_params_updater_settings
    )
    path = tmp_path / "capture_delay.yaml"
    before = "meta:\n  unit: ndelay\ndata:\n  1: 9\n"
    path.write_text(before)
    updater = YamlParamsUpdater(tmp_path, "Q05")

    with pytest.raises(ValueError, match=r"declares meta\.unit='ndelay'"):
        updater.update("5", {"capture_delay_ns": {"value": 704.0, "unit": "ns"}})

    assert path.read_text() == before


def test_missing_unit_is_added_even_when_the_value_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings",
        lambda: {
            "params_updater": {
                "parameter_file_map": {"capture_delay_word": "capture_delay_word.yaml"},
                "mux_file_names": ["capture_delay_word.yaml"],
            }
        },
    )
    (tmp_path / "capture_delay_word.yaml").write_text("data:\n  1: 4\n")
    updater = YamlParamsUpdater(tmp_path, "Q05")

    assert updater.update("5", {"capture_delay_word": {"value": 4, "unit": "word"}}) == {
        "capture_delay_word.yaml"
    }

    word = YAML().load((tmp_path / "capture_delay_word.yaml").read_text())
    assert word["meta"]["unit"] == "word"
    assert dict(word["data"]) == {1: 4}


def test_mux_unit_mismatch_rejects_update_without_changing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings",
        lambda: {
            "params_updater": {
                "parameter_file_map": {"capture_delay_word": "capture_delay_word.yaml"},
                "mux_file_names": ["capture_delay_word.yaml"],
            }
        },
    )
    path = tmp_path / "capture_delay_word.yaml"
    before = "meta:\n  unit: ndelay\ndata:\n  1: 4\n"
    path.write_text(before)
    updater = YamlParamsUpdater(tmp_path, "Q05")

    with pytest.raises(ValueError, match=r"declares meta\.unit='ndelay'"):
        updater.update("5", {"capture_delay_word": {"value": 4, "unit": "word"}})

    assert path.read_text() == before


def test_equal_mux_value_is_rewritten_as_integer(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings",
        lambda: {
            "params_updater": {
                "parameter_file_map": {"capture_delay_word": "capture_delay_word.yaml"},
                "mux_file_names": ["capture_delay_word.yaml"],
            }
        },
    )
    path = tmp_path / "capture_delay_word.yaml"
    path.write_text("meta:\n  unit: word\ndata:\n  1: 4.0\n")
    updater = YamlParamsUpdater(tmp_path, "Q05")

    assert updater.update("5", {"capture_delay_word": {"value": 4, "unit": "word"}}) == {
        "capture_delay_word.yaml"
    }
    assert type(YAML().load(path.read_text())["data"][1]) is int


def test_equal_non_mux_value_keeps_existing_yaml(updater, tmp_path):
    before = (tmp_path / "frequency.yaml").read_text()

    assert updater.update("4", {"frequency": {"value": 4}}) == set()

    assert (tmp_path / "frequency.yaml").read_text() == before


GREEK_MU_US = "μs"
MICRO_SIGN_US = "µs"


@pytest.fixture
def unit_updater(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings",
        lambda: {
            "params_updater": {
                "parameter_file_map": {
                    "t1": "t1.yaml",
                    "dispersive_shift": "dispersive_shift.yaml",
                    "readout_amplitude": "readout_amplitude.yaml",
                    "qubit_anharmonicity": "qubit_anharmonicity.yaml",
                },
            }
        },
    )
    return YamlParamsUpdater(tmp_path, "Q04")


def _load(path):
    return YAML().load(path.read_text())


@pytest.mark.parametrize("existing", [False, True])
def test_time_is_written_in_ns_when_file_has_no_unit(unit_updater, tmp_path, existing):
    path = tmp_path / "t1.yaml"
    if existing:
        path.write_text("data:\n  Q04: 10000.0\n  Q05: 20000.0\n")
    t1 = {"value": 25.5, "unit": GREEK_MU_US}

    assert unit_updater.update("4", {"t1": t1}) == {"t1.yaml"}

    content = _load(path)
    assert "meta" not in content
    assert content["data"]["Q04"] == pytest.approx(25500.0)
    assert unit_updater.verify("4", {"t1": t1}) == {"t1.yaml"}


@pytest.mark.parametrize(
    ("file_unit", "expected"),
    [("us", 25.5), (MICRO_SIGN_US, 25.5), ("ns", 25500.0), ("ms", 0.0255)],
)
def test_time_is_converted_to_declared_file_unit(unit_updater, tmp_path, file_unit, expected):
    path = tmp_path / "t1.yaml"
    path.write_text(f"meta:\n  unit: {file_unit}\ndata:\n  Q04: 1.0\n")
    t1 = {"value": 25.5, "unit": GREEK_MU_US}

    unit_updater.update("4", {"t1": t1})

    content = _load(path)
    assert content["meta"]["unit"] == file_unit
    assert content["data"]["Q04"] == pytest.approx(expected)
    assert unit_updater.verify("4", {"t1": t1}) == {"t1.yaml"}


def test_frequency_is_written_in_ghz_when_file_has_no_unit(unit_updater, tmp_path):
    shift = {"value": -1.5, "unit": "MHz"}

    unit_updater.update("4", {"dispersive_shift": shift})

    assert _load(tmp_path / "dispersive_shift.yaml")["data"]["Q04"] == pytest.approx(-0.0015)
    assert unit_updater.verify("4", {"dispersive_shift": shift}) == {"dispersive_shift.yaml"}


@pytest.mark.parametrize(
    "anharmonicity",
    [ParameterModel(value=-330.0, unit="MHz"), ParameterModel(value=-0.33, unit="GHz")],
)
def test_mhz_and_legacy_ghz_anharmonicity_are_written_in_ghz(unit_updater, tmp_path, anharmonicity):
    params = {"qubit_anharmonicity": anharmonicity}

    unit_updater.update("4", params)

    assert _load(tmp_path / "qubit_anharmonicity.yaml")["data"]["Q04"] == pytest.approx(-0.33)
    assert unit_updater.verify("4", params) == {"qubit_anharmonicity.yaml"}


def test_frequency_keeps_declared_file_unit(unit_updater, tmp_path):
    path = tmp_path / "dispersive_shift.yaml"
    path.write_text("meta:\n  unit: MHz\ndata:\n  Q04: -1.0\n")
    shift = {"value": -1.5, "unit": "mhz"}

    unit_updater.update("4", {"dispersive_shift": shift})

    assert _load(path)["data"]["Q04"] == pytest.approx(-1.5)
    assert unit_updater.verify("4", {"dispersive_shift": shift}) == {"dispersive_shift.yaml"}


def test_equal_converted_value_keeps_existing_yaml(unit_updater, tmp_path):
    path = tmp_path / "t1.yaml"
    before = "data:\n  Q04: 25500.0 # measured\n"
    path.write_text(before)

    assert unit_updater.update("4", {"t1": {"value": 25.5, "unit": GREEK_MU_US}}) == set()
    assert path.read_text() == before


@pytest.mark.parametrize("file_unit", ["GHz", "a.u."])
def test_incompatible_file_unit_rejects_update_without_changing_file(
    unit_updater, tmp_path, file_unit
):
    path = tmp_path / "t1.yaml"
    before = f"meta:\n  unit: {file_unit}\ndata:\n  Q04: 1.0\n"
    path.write_text(before)

    with pytest.raises(ValueError, match="Cannot convert"):
        unit_updater.update("4", {"t1": {"value": 25.5, "unit": GREEK_MU_US}})

    assert path.read_text() == before


def test_greek_mu_file_unit_is_rejected_because_qubex_cannot_read_it(unit_updater, tmp_path):
    path = tmp_path / "t1.yaml"
    before = f"meta:\n  unit: {GREEK_MU_US}\ndata:\n  Q04: 1.0\n"
    path.write_text(before, encoding="utf-8")

    with pytest.raises(ValueError, match="Qubex does not recognize"):
        unit_updater.update("4", {"t1": {"value": 25.5, "unit": GREEK_MU_US}})

    assert path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("value", [True, False, float("inf"), float("-inf")])
def test_bool_and_infinite_values_are_not_written(unit_updater, tmp_path, value):
    assert unit_updater.update("4", {"t1": {"value": value, "unit": GREEK_MU_US}}) == set()
    assert not (tmp_path / "t1.yaml").exists()


@pytest.mark.parametrize("unit", ["a.u.", "dB", "", None])
def test_dimensionless_values_are_written_unchanged(unit_updater, tmp_path, unit):
    path = tmp_path / "readout_amplitude.yaml"
    path.write_text("meta:\n  unit: ns\ndata:\n  Q04: 0.1\n")
    amplitude = {"value": 0.25, "unit": unit}

    unit_updater.update("4", {"readout_amplitude": amplitude})

    assert _load(path)["data"]["Q04"] == pytest.approx(0.25)
    assert unit_updater.verify("4", {"readout_amplitude": amplitude}) == {"readout_amplitude.yaml"}


def test_parameter_model_unit_is_converted(unit_updater, tmp_path):
    t1 = ParameterModel(value=25.5, unit=GREEK_MU_US)

    with unit_updater.applied("4", {"t1": t1}):
        assert _load(tmp_path / "t1.yaml")["data"]["Q04"] == pytest.approx(25500.0)


def test_verify_rejects_value_written_without_conversion(unit_updater, tmp_path):
    (tmp_path / "t1.yaml").write_text("data:\n  Q04: 25.5\n")

    with pytest.raises(ValueError, match=r"expected 25500\.0, got 25\.5"):
        unit_updater.verify("4", {"t1": {"value": 25.5, "unit": GREEK_MU_US}})


def test_apply_records_and_rollback_restores_converted_value(unit_updater, tmp_path):
    path = tmp_path / "t1.yaml"
    before = "data:\n  Q04: 10000.0 # measured\n"
    path.write_text(before)
    t1 = {"value": 25.5, "unit": GREEK_MU_US}
    record = ParamsApplyRecord()

    assert unit_updater.apply("4", {"t1": t1}, record) == {"t1.yaml"}
    assert record.files["t1.yaml"].fields["Q04"].written == pytest.approx(25500.0)
    assert unit_updater.verify("4", {"t1": t1}) == {"t1.yaml"}

    result = unit_updater.rollback(record)

    assert result.restored == ("t1.yaml:Q04",)
    assert result.conflicts == ()
    assert path.read_text() == before


def test_rollback_removes_file_created_with_converted_value(unit_updater, tmp_path):
    record = ParamsApplyRecord()
    unit_updater.apply("4", {"dispersive_shift": {"value": -1.5, "unit": "MHz"}}, record)

    result = unit_updater.rollback(record)

    assert result.removed_files == ("dispersive_shift.yaml",)
    assert not (tmp_path / "dispersive_shift.yaml").exists()
