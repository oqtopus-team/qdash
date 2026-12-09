from pathlib import Path

import pytest

from qdash.backends.qubex import paths
from qdash.backends.qubex.paths import qubex_wiring_path, resolve_qubex_config_dir


def test_config_path_env_wins_when_it_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path))

    assert resolve_qubex_config_dir() == tmp_path.resolve()
    assert qubex_wiring_path("chip-1") == tmp_path.resolve() / "chip-1/config/wiring.yaml"


def test_container_tree_is_used_before_the_repository_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("CONFIG_PATH", raising=False)
    monkeypatch.setattr(paths, "QUBEX_CONFIG_BASE", tmp_path)

    assert resolve_qubex_config_dir() == tmp_path


def test_missing_env_and_container_fall_back_to_the_repository_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "missing"))
    monkeypatch.setattr(paths, "QUBEX_CONFIG_BASE", tmp_path / "no-container")

    assert resolve_qubex_config_dir() == Path("config/qubex-config").resolve()
