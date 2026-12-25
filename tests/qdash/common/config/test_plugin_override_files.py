"""Per-plugin override files, ``<override>/plugins/<plugin id>.yaml``."""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING

import pytest

from qdash.common.config import plugins as plugins_config
from qdash.common.config.loader import (
    PLUGIN_ENTRY_KEYS,
    ConfigLoader,
    PluginsConfigError,
    is_valid_plugin_id,
    list_plugin_override_files,
    load_plugins_layers,
)
from qdash.common.config.plugins import PluginEntryConfig
from qdash.plugin_sdk import plugin as sdk_plugin

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

LEAKED = "PLUGIN_FILE_VALUE"


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


@pytest.fixture
def layers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    base, override = tmp_path / "base", tmp_path / "override"
    base.mkdir()
    override.mkdir()
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", base)
    monkeypatch.setattr(ConfigLoader, "_CONFIG_OVERRIDE_DIR", override)
    plugins_config.clear_cache()
    yield base, override
    plugins_config.clear_cache()


def test_the_entry_keys_are_the_fields_of_a_plugin_entry() -> None:
    assert frozenset(PluginEntryConfig.model_fields) == PLUGIN_ENTRY_KEYS


def test_the_plugin_id_pattern_is_the_sdk_one() -> None:
    from qdash.common.config import loader

    assert loader._PLUGIN_ID_PATTERN.pattern == sdk_plugin._SLUG_PATTERN.pattern


@pytest.mark.parametrize("value", ["slack", "my-lab", "qubex_emulator", "a1"])
def test_valid_plugin_ids(value: str) -> None:
    assert is_valid_plugin_id(value)


@pytest.mark.parametrize("value", ["", "..", "a/b", "a\\b", "Slack", "my lab", "-x", None, 1])
def test_invalid_plugin_ids(value: object) -> None:
    assert not is_valid_plugin_id(value)


def test_a_plugin_file_is_merged_over_the_plugin_entry(layers: tuple[Path, Path]) -> None:
    base, override = layers
    _write(
        base / "app/plugins.yaml",
        "default_backend: qubex\nplugins:\n  slack:\n    config:\n      channel_id: C1\n"
        "      timeout: 5\n",
    )
    _write(override / "app/plugins.yaml", "plugins:\n  slack:\n    config:\n      timeout: 9\n")
    _write(override / "plugins/slack.yaml", "config:\n  channel_id: C2\n")

    assert ConfigLoader.load_plugins() == {
        "default_backend": "qubex",
        "plugins": {"slack": {"config": {"channel_id": "C2", "timeout": 9}}},
    }


def test_a_plugin_file_adds_a_plugin_and_can_disable_it(layers: tuple[Path, Path]) -> None:
    _, override = layers
    _write(override / "plugins/my-lab.yaml", "enabled: false\n")

    assert plugins_config.load_plugins_config().plugins["my-lab"].enabled is False
    assert not plugins_config.is_plugin_enabled("my-lab")


def test_plugin_files_reference_environment_variables(
    layers: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, override = layers
    monkeypatch.setenv("QDASH_TEST_CHANNEL", "C-env")
    _write(override / "plugins/slack.yaml", "config:\n  channel_id: ${QDASH_TEST_CHANNEL}\n")

    assert plugins_config.get_plugin_config("slack") == {"channel_id": "C-env"}


def test_an_empty_plugin_file_changes_nothing(layers: tuple[Path, Path]) -> None:
    base, override = layers
    _write(base / "app/plugins.yaml", "default_backend: qubex\n")
    _write(override / "plugins/slack.yaml", "")

    assert ConfigLoader.load_plugins() == {"default_backend": "qubex"}


def test_hidden_and_other_files_are_ignored(layers: tuple[Path, Path]) -> None:
    _, override = layers
    _write(override / "plugins/.slack.yaml", "enabled: false\n")
    _write(override / "plugins/slack.yml", "enabled: false\n")
    _write(override / "plugins/README.md", "notes\n")

    assert ConfigLoader.load_plugins() == {}


def test_plugin_files_are_read_only_from_the_override_layer(layers: tuple[Path, Path]) -> None:
    base, _ = layers
    _write(base / "plugins/slack.yaml", "enabled: false\n")

    assert ConfigLoader.load_plugins() == {}


def test_without_an_override_directory_no_plugin_file_is_read(tmp_path: Path) -> None:
    _write(tmp_path / "plugins/slack.yaml", "enabled: false\n")

    assert load_plugins_layers(tmp_path, None) == {}


def test_a_file_name_that_is_not_a_plugin_id_raises(layers: tuple[Path, Path]) -> None:
    _, override = layers
    _write(override / "plugins/My Lab.yaml", "enabled: false\n")

    with pytest.raises(PluginsConfigError, match="file name is not a plugin id"):
        ConfigLoader.load_plugins()


def test_a_symbolic_link_out_of_the_override_directory_raises(
    layers: tuple[Path, Path], tmp_path: Path
) -> None:
    _, override = layers
    outside = tmp_path / "outside.yaml"
    _write(outside, f"config:\n  token: {LEAKED}\n")
    (override / "plugins").mkdir()
    (override / "plugins/slack.yaml").symlink_to(outside)

    with pytest.raises(PluginsConfigError, match="symbolic link out of") as info:
        ConfigLoader.load_plugins()

    assert LEAKED not in str(info.value)


def test_a_symbolic_link_inside_the_override_directory_is_read(
    layers: tuple[Path, Path],
) -> None:
    _, override = layers
    _write(override / "shared/slack.yaml", "enabled: false\n")
    (override / "plugins").mkdir()
    (override / "plugins/slack.yaml").symlink_to(override / "shared/slack.yaml")

    assert ConfigLoader.load_plugins() == {"plugins": {"slack": {"enabled": False}}}


def test_a_linked_plugins_directory_outside_the_override_raises(
    layers: tuple[Path, Path], tmp_path: Path
) -> None:
    _, override = layers
    _write(tmp_path / "elsewhere/slack.yaml", "enabled: false\n")
    (override / "plugins").symlink_to(tmp_path / "elsewhere")

    with pytest.raises(PluginsConfigError, match="symbolic link out of"):
        ConfigLoader.load_plugins()


def test_a_directory_named_like_a_plugin_file_raises(layers: tuple[Path, Path]) -> None:
    _, override = layers
    (override / "plugins/slack.yaml").mkdir(parents=True)

    with pytest.raises(PluginsConfigError, match="not a regular file"):
        ConfigLoader.load_plugins()


def test_invalid_yaml_raises_without_quoting_the_file(layers: tuple[Path, Path]) -> None:
    _, override = layers
    _write(override / "plugins/slack.yaml", f"config:\n  token: {LEAKED}\n  bad: [unclosed\n")

    with pytest.raises(PluginsConfigError, match=r"invalid YAML at line \d+") as info:
        ConfigLoader.load_plugins()

    assert LEAKED not in str(info.value)
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


def test_a_file_that_is_not_a_mapping_raises(layers: tuple[Path, Path]) -> None:
    _, override = layers
    _write(override / "plugins/slack.yaml", f"- {LEAKED}\n")

    with pytest.raises(PluginsConfigError, match="must hold a mapping") as info:
        ConfigLoader.load_plugins()

    assert LEAKED not in str(info.value)


def test_settings_outside_config_are_named_but_their_values_are_not(
    layers: tuple[Path, Path],
) -> None:
    _, override = layers
    _write(override / "plugins/slack.yaml", f"enabled: true\nbot_token: {LEAKED}\n")

    with pytest.raises(PluginsConfigError, match=re.escape("sets 'bot_token'")) as info:
        ConfigLoader.load_plugins()

    assert LEAKED not in str(info.value)


def test_an_invalid_value_names_the_setting_only(layers: tuple[Path, Path]) -> None:
    _, override = layers
    _write(override / "plugins/slack.yaml", f"enabled: {LEAKED}\n")

    with pytest.raises(PluginsConfigError, match=r"plugins\.slack\.enabled: bool_parsing") as info:
        plugins_config.load_plugins_config()

    assert LEAKED not in str(info.value)


def test_files_are_listed_in_name_order(tmp_path: Path) -> None:
    for name in ("zeta.yaml", "alpha.yaml", "bad name.yaml"):
        _write(tmp_path / "plugins" / name, "")

    files = list_plugin_override_files(tmp_path)

    assert [file.path.name for file in files] == ["alpha.yaml", "bad name.yaml", "zeta.yaml"]
    assert [file.plugin_id for file in files] == ["alpha", None, "zeta"]
    assert [file.problem is None for file in files] == [True, False, True]


def test_an_explicit_environment_expands_references(tmp_path: Path) -> None:
    override = tmp_path / "override"
    _write(override / "plugins/slack.yaml", "config:\n  a: ${ONLY_HERE}\n  b: $MISSING_VAR\n")

    data = load_plugins_layers(tmp_path / "base", override, environ={"ONLY_HERE": "x"})

    assert "ONLY_HERE" not in os.environ
    assert data == {"plugins": {"slack": {"config": {"a": "x", "b": "$MISSING_VAR"}}}}
