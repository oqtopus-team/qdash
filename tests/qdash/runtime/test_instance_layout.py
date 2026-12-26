"""The plugin data directories of an instance home."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from qdash.plugin_sdk import resolve_plugin_data_dir
from qdash.runtime.instance import InstanceLayout

if TYPE_CHECKING:
    from pathlib import Path


def test_each_plugin_gets_a_directory_under_data_plugins(tmp_path: Path) -> None:
    layout = InstanceLayout(tmp_path / "home")

    assert layout.plugins_data_dir == tmp_path / "home" / "data" / "plugins"
    assert layout.plugin_data_dir("slack") == layout.plugins_data_dir / "slack"


def test_the_directory_is_the_one_a_plugin_resolves_in_the_services(tmp_path: Path) -> None:
    layout = InstanceLayout((tmp_path / "home").resolve())
    # The services run with QDASH_HOME set to the home (local_env.service_env).
    environ = {"QDASH_HOME": str(layout.home)}

    assert layout.plugin_data_dir("my-lab") == resolve_plugin_data_dir("my-lab", environ=environ)


def test_two_homes_never_share_a_plugin_directory(tmp_path: Path) -> None:
    first, second = InstanceLayout(tmp_path / "a"), InstanceLayout(tmp_path / "b")

    assert first.plugin_data_dir("qubex") != second.plugin_data_dir("qubex")


@pytest.mark.parametrize("plugin_id", ["", "..", "../x", "a/b", "a\\b", "Slack"])
def test_an_id_that_could_leave_the_directory_is_rejected(tmp_path: Path, plugin_id: str) -> None:
    with pytest.raises(ValueError, match="Invalid plugin id"):
        InstanceLayout(tmp_path).plugin_data_dir(plugin_id)


def test_create_makes_only_the_qubex_configuration_tree_under_plugins(tmp_path: Path) -> None:
    layout = InstanceLayout(tmp_path / "home")

    layout.create()

    assert layout.config_tree_dir == layout.qubex_config_dir == layout.plugin_data_dir("qubex")
    assert list(layout.plugins_data_dir.iterdir()) == [layout.qubex_config_dir]
    assert list(layout.qubex_config_dir.iterdir()) == []
    assert not layout.legacy_config_tree_dir.exists()
