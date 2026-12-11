"""``QDASH_CONFIG_DIR`` and ``CALIB_DATA_PATH`` locate a host process's directories."""

from __future__ import annotations

from pathlib import Path

import pytest

from qdash.common.config import paths


@pytest.mark.parametrize("value", ["", "   "])
def test_an_empty_variable_counts_as_unset(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("QDASH_CONFIG_DIR", value)

    assert paths.env_dir("QDASH_CONFIG_DIR") is None


def test_a_variable_resolves_to_an_absolute_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("QDASH_CONFIG_DIR", " lab/config ")

    assert paths.env_dir("QDASH_CONFIG_DIR") == (tmp_path / "lab" / "config").resolve()


def test_a_home_relative_variable_expands(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CALIB_DATA_PATH", "~/calib_data")

    assert paths.resolve_calib_data_base() == (tmp_path / "calib_data").resolve()


def test_qdash_config_dir_wins_even_before_it_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    container = tmp_path / "app" / "config"
    container.mkdir(parents=True)
    monkeypatch.setattr(paths, "CONFIG_DIR", container)
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(tmp_path / "lab"))

    assert paths.resolve_config_dir() == (tmp_path / "lab").resolve()


def test_config_dir_prefers_the_container_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    container = tmp_path / "app" / "config"
    container.mkdir(parents=True)
    monkeypatch.delenv("QDASH_CONFIG_DIR", raising=False)
    monkeypatch.setattr(paths, "CONFIG_DIR", container)

    assert paths.resolve_config_dir() == container


def test_config_dir_falls_back_to_the_repository(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("QDASH_CONFIG_DIR", raising=False)
    monkeypatch.setattr(paths, "CONFIG_DIR", tmp_path / "missing")

    assert paths.resolve_config_dir() == paths.LOCAL_CONFIG_DIR
    assert (paths.LOCAL_CONFIG_DIR / "app" / "settings.yaml").is_file()


def test_config_dir_is_the_container_path_when_nothing_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("QDASH_CONFIG_DIR", raising=False)
    monkeypatch.setattr(paths, "CONFIG_DIR", tmp_path / "missing")
    monkeypatch.setattr(paths, "LOCAL_CONFIG_DIR", tmp_path / "also-missing")

    assert paths.resolve_config_dir() == tmp_path / "missing"


def test_calib_data_base_follows_calib_data_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path / "first"))
    first = paths.resolve_calib_data_base()
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path / "second"))

    assert (first, paths.resolve_calib_data_base()) == (
        (tmp_path / "first").resolve(),
        (tmp_path / "second").resolve(),
    )


@pytest.mark.parametrize("value", [None, "", "  "])
def test_calib_data_base_defaults_to_the_container_path(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("CALIB_DATA_PATH", raising=False)
    else:
        monkeypatch.setenv("CALIB_DATA_PATH", value)

    assert paths.resolve_calib_data_base() == Path("/app/calib_data") == paths.CALIB_DATA_BASE
