import json
import subprocess
import sys
from pathlib import Path

import pytest

from qdash_qubex.config import paths
from qdash_qubex.config.paths import qubex_wiring_path, resolve_qubex_config_dir


def test_qubex_config_path_wins_over_the_legacy_config_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    canonical, legacy = tmp_path / "canonical", tmp_path / "legacy"
    canonical.mkdir()
    legacy.mkdir()
    monkeypatch.setenv("QUBEX_CONFIG_PATH", str(canonical))
    monkeypatch.setenv("CONFIG_PATH", str(legacy))
    monkeypatch.setenv("QDASH_HOME", str(tmp_path / "home"))

    assert resolve_qubex_config_dir() == canonical.resolve()


def test_a_missing_qubex_config_path_falls_back_to_config_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Compose passes the host value into the container, where only the mount exists.
    monkeypatch.setenv("QUBEX_CONFIG_PATH", str(tmp_path / "missing"))
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path))

    assert resolve_qubex_config_dir() == tmp_path.resolve()


def test_qubex_config_path_wins_over_qdash_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("CONFIG_PATH", raising=False)
    monkeypatch.setenv("QUBEX_CONFIG_PATH", str(tmp_path))
    monkeypatch.setenv("QDASH_HOME", str(tmp_path / "home"))

    assert resolve_qubex_config_dir() == tmp_path.resolve()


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


def test_default_paths_follow_the_config_path_the_api_resolves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path))
    monkeypatch.setattr(paths, "_default_qubex_paths", None)

    layout = paths.get_qubex_paths()

    assert layout.config_dir("chip-1") == tmp_path.resolve() / "chip-1/config"
    assert layout.wiring_yaml("chip-1") == qubex_wiring_path("chip-1")


def test_qdash_home_holds_the_tree_without_config_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    container = tmp_path / "container"
    container.mkdir()
    monkeypatch.delenv("CONFIG_PATH", raising=False)
    monkeypatch.setenv("QDASH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(paths, "QUBEX_CONFIG_BASE", container)

    assert resolve_qubex_config_dir() == (tmp_path / "home").resolve() / "data/plugins/qubex"


def test_config_path_wins_over_qdash_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path))
    monkeypatch.setenv("QDASH_HOME", str(tmp_path / "home"))

    assert resolve_qubex_config_dir() == tmp_path.resolve()


def test_a_host_config_path_missing_in_the_container_keeps_the_mount(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Compose passes .env's host CONFIG_PATH into the container, which mounts it elsewhere.
    monkeypatch.setenv("CONFIG_PATH", "/home/lab/qubex-config-not-here")
    monkeypatch.setattr(paths, "QUBEX_CONFIG_BASE", tmp_path)

    assert resolve_qubex_config_dir() == tmp_path


def test_an_sdk_without_the_helper_reaches_the_version_handshake(tmp_path: Path) -> None:
    """An SDK older than contract 1.4.0 must reject the plugin, not fail importing it."""
    code = (
        "import json\n"
        "import qdash.plugin_sdk as sdk, qdash.plugin_sdk.runtime as runtime\n"
        "del sdk.resolve_plugin_data_dir, runtime.resolve_plugin_data_dir\n"
        "from qdash.plugin_sdk import PluginCompatibilityError\n"
        "from qdash.plugin_sdk.compatibility import check_sdk_api_compatibility\n"
        "from qdash_qubex.plugin import PLUGIN\n"
        "try:\n"
        "    check_sdk_api_compatibility(PLUGIN.sdk_api_version, plugin_name='qubex',"
        " current='1.3.0')\n"
        "    outcome = 'accepted'\n"
        "except PluginCompatibilityError:\n"
        "    outcome = 'rejected'\n"
        "print(json.dumps([PLUGIN.sdk_api_version, outcome]))\n"
    )
    result = subprocess.run(  # noqa: S603 - this interpreter with fixed arguments
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, cwd=tmp_path
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["1.4.0", "rejected"]
