"""The configuration override layer deep-merged over the bundled configuration."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from qdash.common.config import paths as paths_module
from qdash.common.config.agent_profile import (
    AGENT_CONFIG_PATH_ENV,
    AGENT_PROFILE_ENV,
    CHAT_CONFIG_PATH_ENV,
    EVALUATION_CONFIG_PATH_ENV,
    LEGACY_AGENT_CONFIG_PATH_ENV,
    LEGACY_AGENT_PROFILE_ENV,
    AgentProfileError,
)
from qdash.common.config.loader import ConfigLoader, PluginsConfigError
from qdash.common.config.paths import (
    CONFIG_DIR,
    CONFIG_OVERRIDE_DIR_ENV,
    resolve_config_override_dir,
)
from qdash.common.config.plugins import PluginsConfig
from qdash.common.config.topology import list_topologies, load_topology
from qdash.common.infrastructure import logging as logging_config

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.usefixtures("reset_topology_config_caches")

SELECTION_ENV = (
    AGENT_PROFILE_ENV,
    LEGACY_AGENT_PROFILE_ENV,
    AGENT_CONFIG_PATH_ENV,
    LEGACY_AGENT_CONFIG_PATH_ENV,
    CHAT_CONFIG_PATH_ENV,
    EVALUATION_CONFIG_PATH_ENV,
    CONFIG_OVERRIDE_DIR_ENV,
)


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _topology(topology_id: str, name: str) -> str:
    return (
        f"id: {topology_id}\nname: {name}\ngrid_size: 2\nnum_qubits: 2\nmuxes: {{}}\n"
        "qubits:\n  0: {row: 0, col: 0}\n  1: {row: 0, col: 1}\ncouplings:\n  - [0, 1]\n"
    )


@pytest.fixture
def layers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    """A base and an override directory; the override starts empty."""
    base, override = tmp_path / "base", tmp_path / "override"
    base.mkdir()
    override.mkdir()
    for name in SELECTION_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", base)
    monkeypatch.setattr(ConfigLoader, "_CONFIG_OVERRIDE_DIR", override)
    ConfigLoader.clear_cache()
    yield base, override
    ConfigLoader.clear_cache()


class TestOverrideDirResolution:
    def test_the_variable_names_the_override_dir(self, monkeypatch, tmp_path):
        monkeypatch.setenv(CONFIG_OVERRIDE_DIR_ENV, str(tmp_path / "site"))

        assert resolve_config_override_dir() == (tmp_path / "site").resolve()

    @pytest.mark.parametrize("value", ["", "  "])
    def test_an_empty_variable_counts_as_unset(self, monkeypatch, tmp_path, value):
        monkeypatch.setenv(CONFIG_OVERRIDE_DIR_ENV, value)
        monkeypatch.setattr(paths_module, "CONFIG_OVERRIDE_DIR", tmp_path / "missing")

        assert resolve_config_override_dir() is None

    def test_the_container_dir_is_used_only_when_it_exists(self, monkeypatch, tmp_path):
        monkeypatch.delenv(CONFIG_OVERRIDE_DIR_ENV, raising=False)
        container = tmp_path / "config.d"
        monkeypatch.setattr(paths_module, "CONFIG_OVERRIDE_DIR", container)

        assert resolve_config_override_dir() is None
        container.mkdir()
        assert resolve_config_override_dir() == container
        assert resolve_config_override_dir(CONFIG_DIR) == container

    def test_the_container_dir_is_ignored_beside_another_base_dir(self, monkeypatch, tmp_path):
        monkeypatch.delenv(CONFIG_OVERRIDE_DIR_ENV, raising=False)
        container = tmp_path / "config.d"
        container.mkdir()
        monkeypatch.setattr(paths_module, "CONFIG_OVERRIDE_DIR", container)

        assert resolve_config_override_dir(tmp_path / "lab-config") is None

    def test_the_variable_applies_beside_any_base_dir(self, monkeypatch, tmp_path):
        monkeypatch.setenv(CONFIG_OVERRIDE_DIR_ENV, str(tmp_path / "site"))

        assert resolve_config_override_dir(tmp_path / "lab") == (tmp_path / "site").resolve()

    def test_a_replaced_config_dir_never_reads_the_container_override(self, monkeypatch, tmp_path):
        monkeypatch.delenv(CONFIG_OVERRIDE_DIR_ENV, raising=False)
        container = tmp_path / "config.d"
        _write(container / "app" / "settings.yaml", "ui:\n  theme: host\n")
        monkeypatch.setattr(paths_module, "CONFIG_OVERRIDE_DIR", container)
        monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path / "base")

        assert ConfigLoader.get_config_override_dir() is None

    def test_a_replaced_config_dir_reads_an_explicit_override(self, monkeypatch, tmp_path):
        monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path / "base")
        monkeypatch.setenv(CONFIG_OVERRIDE_DIR_ENV, str(tmp_path / "site"))

        assert ConfigLoader.get_config_override_dir() == (tmp_path / "site").resolve()

    def test_a_replaced_override_dir_wins_over_the_variable(self, monkeypatch, tmp_path):
        monkeypatch.setenv(CONFIG_OVERRIDE_DIR_ENV, str(tmp_path / "site"))
        monkeypatch.setattr(ConfigLoader, "_CONFIG_OVERRIDE_DIR", tmp_path / "test")

        assert ConfigLoader.get_config_override_dir() == tmp_path / "test"


class TestYamlConfigs:
    @pytest.mark.parametrize(
        ("filename", "load"),
        [
            ("app/settings.yaml", ConfigLoader.load_settings),
            ("app/workflow.yaml", ConfigLoader.load_workflow),
            ("domain/metrics.yaml", ConfigLoader.load_metrics),
        ],
    )
    def test_the_override_is_deep_merged_over_the_base(self, layers, filename, load):
        base, override = layers
        _write(base / filename, "a:\n  keep: 1\n  change: 2\nlist: [1, 2]\nonly_base: x\n")
        _write(override / filename, "a:\n  change: 3\n  add: 4\nlist: [9]\n")

        assert load() == {
            "a": {"keep": 1, "change": 3, "add": 4},
            "list": [9],
            "only_base": "x",
        }

    def test_an_empty_override_dir_changes_nothing(self, layers):
        base, _ = layers
        _write(base / "app" / "settings.yaml", "ui:\n  theme: base\n")

        assert ConfigLoader.load_settings() == {"ui": {"theme": "base"}}

    def test_a_missing_override_dir_changes_nothing(self, layers, monkeypatch, tmp_path):
        base, _ = layers
        _write(base / "app" / "settings.yaml", "ui:\n  theme: base\n")
        monkeypatch.setattr(ConfigLoader, "_CONFIG_OVERRIDE_DIR", tmp_path / "missing")

        assert ConfigLoader.load_settings() == {"ui": {"theme": "base"}}

    def test_an_empty_override_file_changes_nothing(self, layers):
        base, override = layers
        _write(base / "app" / "settings.yaml", "ui:\n  theme: base\n")
        _write(override / "app" / "settings.yaml", "")

        assert ConfigLoader.load_settings() == {"ui": {"theme": "base"}}

    def test_an_override_file_without_a_base_file_is_read(self, layers):
        _, override = layers
        _write(override / "app" / "workflow.yaml", "github:\n  enabled: true\n")

        assert ConfigLoader.load_workflow() == {"github": {"enabled": True}}

    def test_the_override_expands_environment_variables(self, layers, monkeypatch):
        base, override = layers
        monkeypatch.setenv("QDASH_TEST_THEME", "site")
        _write(base / "app" / "settings.yaml", "ui:\n  theme: base\n")
        _write(override / "app" / "settings.yaml", "ui:\n  theme: ${QDASH_TEST_THEME}\n")

        assert ConfigLoader.load_settings() == {"ui": {"theme": "site"}}


class TestWorkflowPluginConfig:
    """``plugins.qubex.config`` wins over the legacy and bundled ``app/workflow.yaml``."""

    BASE = (
        "seed_import:\n  params_file_names: [base.yaml]\n"
        "params_updater:\n  parameter_file_map: {t1: t1.yaml, t2: t2.yaml}\n"
        "github:\n  enabled: true\n  branch: main\n"
        "other:\n  kept: true\n"
    )

    def test_bundled_defaults_alone(self, layers):
        base, _ = layers
        _write(base / "app" / "workflow.yaml", self.BASE)

        workflow = ConfigLoader.load_workflow()

        assert workflow["github"] == {"enabled": True, "branch": "main"}
        assert workflow["other"] == {"kept": True}

    def test_the_plugin_file_wins_over_the_legacy_override_and_the_base(self, layers):
        base, override = layers
        _write(base / "app" / "workflow.yaml", self.BASE)
        _write(
            override / "app" / "workflow.yaml",
            "github:\n  branch: legacy\n  enabled: false\n"
            "seed_import:\n  params_file_names: [legacy.yaml]\n",
        )
        _write(
            override / "plugins" / "qubex.yaml",
            "config:\n  github:\n    branch: lab\n"
            "  params_updater:\n    parameter_file_map: {t1: t1_lab.yaml}\n",
        )

        workflow = ConfigLoader.load_workflow()

        assert workflow["github"] == {"enabled": False, "branch": "lab"}
        assert workflow["seed_import"] == {"params_file_names": ["legacy.yaml"]}
        assert workflow["params_updater"] == {
            "parameter_file_map": {"t1": "t1_lab.yaml", "t2": "t2.yaml"}
        }
        assert workflow["other"] == {"kept": True}

    def test_plugins_yaml_sets_the_plugin_config_too(self, layers):
        base, override = layers
        _write(base / "app" / "workflow.yaml", self.BASE)
        _write(
            override / "app" / "plugins.yaml",
            "plugins:\n  qubex:\n    config:\n      seed_import:\n        params_file_names: []\n",
        )

        assert ConfigLoader.load_workflow()["seed_import"] == {"params_file_names": []}

    def test_other_plugin_config_keys_are_not_workflow_settings(self, layers):
        base, override = layers
        _write(base / "app" / "workflow.yaml", self.BASE)
        _write(override / "plugins" / "qubex.yaml", "config:\n  unrelated: 1\n")
        _write(override / "plugins" / "slack.yaml", "config:\n  github: {branch: x}\n")

        workflow = ConfigLoader.load_workflow()

        assert "unrelated" not in workflow
        assert workflow["github"]["branch"] == "main"

    def test_a_plugin_entry_without_config_changes_nothing(self, layers):
        base, override = layers
        _write(base / "app" / "workflow.yaml", self.BASE)
        _write(override / "plugins" / "qubex.yaml", "enabled: true\n")

        assert ConfigLoader.load_workflow()["github"] == {"enabled": True, "branch": "main"}

    def test_a_disabled_plugin_contributes_no_workflow_settings(self, layers):
        base, override = layers
        _write(base / "app" / "workflow.yaml", self.BASE)
        _write(
            override / "plugins" / "qubex.yaml",
            "enabled: false\nconfig:\n  github: {branch: lab}\n",
        )

        assert ConfigLoader.load_workflow()["github"] == {"enabled": True, "branch": "main"}

    @pytest.mark.parametrize(
        "enabled",
        ["${QDASH_TEST_QUBEX_ENABLED}", '"false"', "0", "'no'", "off"],
        ids=["expanded-variable", "quoted-false", "zero", "quoted-no", "off"],
    )
    def test_enabled_reads_as_the_plugin_configuration_reads_it(self, layers, monkeypatch, enabled):
        """What disables the plugin in config view and validate disables its settings here."""
        base, override = layers
        monkeypatch.setenv("QDASH_TEST_QUBEX_ENABLED", "false")
        _write(base / "app" / "workflow.yaml", self.BASE)
        _write(
            override / "plugins" / "qubex.yaml",
            f"enabled: {enabled}\nconfig:\n  github: {{branch: lab}}\n",
        )

        assert (
            PluginsConfig.model_validate(ConfigLoader.load_plugins()).plugins["qubex"].enabled
            is False
        )
        assert ConfigLoader.load_workflow()["github"] == {"enabled": True, "branch": "main"}

    @pytest.mark.parametrize("enabled", ['"true"', "1", "${QDASH_TEST_QUBEX_ENABLED}"])
    def test_a_truthy_enabled_applies_the_settings(self, layers, monkeypatch, enabled):
        base, override = layers
        monkeypatch.setenv("QDASH_TEST_QUBEX_ENABLED", "true")
        _write(base / "app" / "workflow.yaml", self.BASE)
        _write(
            override / "plugins" / "qubex.yaml",
            f"enabled: {enabled}\nconfig:\n  github: {{branch: lab}}\n",
        )

        assert ConfigLoader.load_workflow()["github"]["branch"] == "lab"

    def test_an_invalid_enabled_fails_as_the_plugin_configuration_does(self, layers):
        base, override = layers
        _write(base / "app" / "workflow.yaml", self.BASE)
        _write(override / "plugins" / "qubex.yaml", "enabled: maybe-secret\n")

        with pytest.raises(PluginsConfigError) as info:
            ConfigLoader.load_workflow()
        assert "plugins.qubex: enabled: bool_parsing" in str(info.value)
        assert "maybe-secret" not in str(info.value)

    def test_clear_cache_rereads_the_plugin_file(self, layers):
        base, override = layers
        _write(base / "app" / "workflow.yaml", self.BASE)
        assert ConfigLoader.load_workflow()["github"]["branch"] == "main"

        _write(override / "plugins" / "qubex.yaml", "config:\n  github: {branch: lab}\n")
        ConfigLoader.clear_cache()

        assert ConfigLoader.load_workflow()["github"]["branch"] == "lab"


class TestPlugins:
    def test_the_override_is_deep_merged_over_the_base(self, layers):
        base, override = layers
        _write(
            base / "app" / "plugins.yaml",
            "default_backend: qubex\nbackends:\n  qubex:\n    enabled: true\n",
        )
        _write(
            override / "app" / "plugins.yaml",
            "default_backend: lab\nbackends:\n  lab:\n    enabled: true\n",
        )

        assert ConfigLoader.load_plugins() == {
            "default_backend": "lab",
            "backends": {"qubex": {"enabled": True}, "lab": {"enabled": True}},
        }

    def test_an_override_without_plugins_yaml_keeps_the_base(self, layers):
        base, _ = layers
        _write(base / "app" / "plugins.yaml", "default_backend: qubex\n")

        assert ConfigLoader.load_plugins() == {"default_backend": "qubex"}

    def test_an_empty_override_plugins_yaml_keeps_the_base(self, layers):
        base, override = layers
        _write(base / "app" / "plugins.yaml", "default_backend: qubex\n")
        _write(override / "app" / "plugins.yaml", "")

        assert ConfigLoader.load_plugins() == {"default_backend": "qubex"}

    def test_a_legacy_backend_yaml_in_the_override_raises(self, layers):
        base, override = layers
        _write(base / "app" / "plugins.yaml", "default_backend: qubex\n")
        _write(override / "app" / "backend.yaml", "default_backend: lab\n")

        with pytest.raises(PluginsConfigError) as info:
            ConfigLoader.load_plugins()

        message = str(info.value)
        assert f"Rename '{override}/app/backend.yaml' to '{override}/app/plugins.yaml'" in message

    def test_a_legacy_backend_yaml_beside_plugins_yaml_in_the_override_is_ignored(self, layers):
        _, override = layers
        _write(override / "app" / "plugins.yaml", "default_backend: lab\n")
        _write(override / "app" / "backend.yaml", "default_backend: old\n")

        assert ConfigLoader.load_plugins() == {"default_backend": "lab"}

    def test_a_legacy_backend_yaml_in_the_base_still_raises(self, layers):
        base, override = layers
        _write(base / "app" / "backend.yaml", "default_backend: qubex\n")
        _write(override / "app" / "plugins.yaml", "default_backend: lab\n")

        with pytest.raises(PluginsConfigError, match=r"Rename 'config/app/backend\.yaml'"):
            ConfigLoader.load_plugins()

    @pytest.mark.parametrize("layer", ["base", "override"])
    def test_a_non_mapping_root_in_either_layer_raises(self, layers, layer):
        base, override = layers
        target = base if layer == "base" else override
        _write(target / "app" / "plugins.yaml", "- qubex\n")

        with pytest.raises(PluginsConfigError, match="must hold a mapping of settings, not a list"):
            ConfigLoader.load_plugins()


CHAT = "chat_models:\n  - provider: openai\n    name: {name}\n"
EVALUATION = "evaluation_models:\n  - provider: openai\n    name: {name}\n"


class TestAgent:
    def test_override_config_yaml_is_deep_merged(self, layers):
        base, override = layers
        _write(base / "agent" / "config.yaml", "enabled: true\ntask_chat:\n  a: 1\n  b: 2\n")
        _write(override / "agent" / "config.yaml", "task_chat:\n  b: 3\n")

        assert ConfigLoader.load_agent() == {"enabled": True, "task_chat": {"a": 1, "b": 3}}

    def test_override_chat_yaml_replaces_the_model_list_only(self, layers):
        base, override = layers
        _write(base / "agent" / "config.yaml", "enabled: true\n")
        _write(base / "agent" / "chat.yaml", CHAT.format(name="base-chat"))
        _write(base / "agent" / "evaluation.yaml", EVALUATION.format(name="base-eval"))
        _write(override / "agent" / "chat.yaml", CHAT.format(name="site-chat"))

        assert ConfigLoader.load_agent() == {
            "enabled": True,
            "chat_models": [{"provider": "openai", "name": "site-chat"}],
            "evaluation_models": [{"provider": "openai", "name": "base-eval"}],
        }

    def test_an_override_without_agent_dir_keeps_the_base(self, layers):
        base, _ = layers
        _write(base / "agent" / "config.yaml", "enabled: true\n")
        _write(base / "agent" / "chat.yaml", CHAT.format(name="base-chat"))

        assert ConfigLoader.get_agent_override_dir() is None
        assert ConfigLoader.load_agent() == {
            "enabled": True,
            "chat_models": [{"provider": "openai", "name": "base-chat"}],
        }

    def test_a_legacy_copilot_override_dir_is_read(self, layers):
        base, override = layers
        _write(base / "agent" / "config.yaml", "enabled: true\n")
        _write(override / "copilot" / "config.yaml", "enabled: false\n")

        assert ConfigLoader.load_agent() == {"enabled": False}

    def test_agent_config_path_disables_the_override(self, layers, monkeypatch, tmp_path):
        _, override = layers
        explicit = tmp_path / "explicit" / "config.yaml"
        _write(explicit, "enabled: true\n")
        _write(override / "agent" / "config.yaml", "enabled: false\n")
        monkeypatch.setenv(AGENT_CONFIG_PATH_ENV, str(explicit))

        assert ConfigLoader.load_agent() == {"enabled": True}

    def test_chat_config_path_is_used_without_the_override_chat(
        self, layers, monkeypatch, tmp_path
    ):
        base, override = layers
        _write(base / "agent" / "config.yaml", "enabled: true\n")
        chat = tmp_path / "explicit-chat.yaml"
        _write(chat, CHAT.format(name="explicit-chat"))
        _write(override / "agent" / "chat.yaml", CHAT.format(name="site-chat"))
        _write(override / "agent" / "evaluation.yaml", EVALUATION.format(name="site-eval"))
        monkeypatch.setenv(CHAT_CONFIG_PATH_ENV, str(chat))

        assert ConfigLoader.load_agent() == {
            "enabled": True,
            "chat_models": [{"provider": "openai", "name": "explicit-chat"}],
            "evaluation_models": [{"provider": "openai", "name": "site-eval"}],
        }

    def test_a_profile_only_in_the_override_is_read(self, layers, monkeypatch):
        base, override = layers
        _write(base / "agent" / "config.yaml", "enabled: true\n")
        profile = override / "agent" / "profiles" / "lab"
        _write(profile / "chat.yaml", CHAT.format(name="lab-chat"))
        _write(profile / "evaluation.yaml", EVALUATION.format(name="lab-eval"))
        monkeypatch.setenv(AGENT_PROFILE_ENV, "lab")

        assert ConfigLoader.load_agent() == {
            "enabled": True,
            "chat_models": [{"provider": "openai", "name": "lab-chat"}],
            "evaluation_models": [{"provider": "openai", "name": "lab-eval"}],
        }

    def test_an_override_profile_file_replaces_the_base_file(self, layers, monkeypatch):
        base, override = layers
        _write(base / "agent" / "config.yaml", "enabled: true\n")
        base_profile = base / "agent" / "profiles" / "lab"
        _write(base_profile / "chat.yaml", CHAT.format(name="base-chat"))
        _write(base_profile / "evaluation.yaml", EVALUATION.format(name="base-eval"))
        _write(override / "agent" / "profiles" / "lab" / "chat.yaml", CHAT.format(name="site-chat"))
        monkeypatch.setenv(AGENT_PROFILE_ENV, "lab")

        assert ConfigLoader.load_agent() == {
            "enabled": True,
            "chat_models": [{"provider": "openai", "name": "site-chat"}],
            "evaluation_models": [{"provider": "openai", "name": "base-eval"}],
        }

    def test_an_invalid_override_profile_file_raises(self, layers, monkeypatch):
        base, override = layers
        base_profile = base / "agent" / "profiles" / "lab"
        _write(base_profile / "chat.yaml", CHAT.format(name="base-chat"))
        _write(base_profile / "evaluation.yaml", EVALUATION.format(name="base-eval"))
        _write(override / "agent" / "profiles" / "lab" / "chat.yaml", "chat_models: []\n")
        monkeypatch.setenv(AGENT_PROFILE_ENV, "lab")

        with pytest.raises(AgentProfileError, match="must list at least one model"):
            ConfigLoader.load_agent()

    def test_a_profile_file_missing_from_every_layer_raises(self, layers, monkeypatch):
        _, override = layers
        _write(override / "agent" / "profiles" / "lab" / "chat.yaml", CHAT.format(name="lab-chat"))
        monkeypatch.setenv(AGENT_PROFILE_ENV, "lab")

        with pytest.raises(AgentProfileError, match=r"evaluation\.yaml"):
            ConfigLoader.load_agent()

    def test_a_profile_in_no_layer_names_both_directories(self, layers, monkeypatch):
        base, override = layers
        (override / "agent").mkdir()
        monkeypatch.setenv(AGENT_PROFILE_ENV, "lab")

        with pytest.raises(AgentProfileError) as info:
            ConfigLoader.load_agent()

        message = str(info.value)
        assert str(base / "agent" / "profiles" / "lab") in message
        assert str(override / "agent" / "profiles" / "lab") in message


class TestTopologies:
    def test_an_override_topology_adds_an_id(self, layers):
        base, override = layers
        _write(base / "domain" / "topologies" / "core.yaml", _topology("core", "Core"))
        _write(override / "domain" / "topologies" / "site.yaml", _topology("site", "Site"))

        assert [item["id"] for item in list_topologies()] == ["core", "site"]
        assert load_topology("site").name == "Site"
        assert load_topology("core").name == "Core"

    def test_an_override_topology_replaces_the_core_one(self, layers):
        base, override = layers
        _write(base / "domain" / "topologies" / "core.yaml", _topology("core", "Core"))
        _write(base / "domain" / "topologies" / "other.yaml", _topology("other", "Other"))
        _write(override / "domain" / "topologies" / "core.yml", _topology("core", "Site core"))

        assert {item["id"]: item["name"] for item in list_topologies()} == {
            "core": "Site core",
            "other": "Other",
        }
        assert load_topology("core").name == "Site core"

    def test_an_override_without_topologies_keeps_the_core_ones(self, layers):
        base, _ = layers
        _write(base / "domain" / "topologies" / "core.yaml", _topology("core", "Core"))

        assert [item["id"] for item in list_topologies()] == ["core"]

    def test_an_override_topology_whose_id_differs_from_its_file_name_is_skipped(self, layers):
        base, override = layers
        _write(base / "domain" / "topologies" / "core.yaml", _topology("core", "Core"))
        # A copied template still declaring the base ID would list "core" twice, or under
        # an ID load_topology() cannot find in the override layer.
        _write(override / "domain" / "topologies" / "site.yaml", _topology("core", "Copied"))
        _write(override / "domain" / "topologies" / "core.yaml", _topology("other", "Wrong"))
        _write(override / "domain" / "topologies" / "core.yml", _topology("core", "Site core"))

        assert {item["id"]: item["name"] for item in list_topologies()} == {"core": "Site core"}
        assert load_topology("core").name == "Site core"
        with pytest.raises(FileNotFoundError):
            load_topology("site")

    def test_a_missing_topology_still_raises(self, layers):
        with pytest.raises(FileNotFoundError):
            load_topology("absent")


class TestLogging:
    @pytest.fixture
    def logging_layers(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
        base = tmp_path / "base" / "app" / "logging"
        override = tmp_path / "override"
        _write(base / "api.yaml", "version: 1\nroot:\n  level: INFO\n")
        monkeypatch.setattr(logging_config, "_CONFIG_DIR", base)
        monkeypatch.setenv(CONFIG_OVERRIDE_DIR_ENV, str(override))
        return base, override

    def test_an_override_logging_file_wins(self, logging_layers):
        _, override = logging_layers
        _write(override / "app" / "logging" / "api.yaml", "version: 1\n")

        assert logging_config._override_logging_yaml("api", None) == (
            override.resolve() / "app" / "logging" / "api.yaml"
        )

    def test_a_logging_file_absent_from_the_override_falls_back(self, logging_layers):
        _, override = logging_layers
        _write(override / "app" / "logging" / "workflow.yaml", "version: 1\n")

        assert logging_config._override_logging_yaml("api", None) is None

    def test_an_explicit_config_dir_is_not_layered(self, logging_layers, tmp_path):
        _, override = logging_layers
        _write(override / "app" / "logging" / "api.yaml", "version: 1\n")

        assert logging_config._override_logging_yaml("api", tmp_path / "own") is None

    def test_setup_logging_applies_the_override_file(self, logging_layers, monkeypatch, tmp_path):
        _, override = logging_layers
        _write(
            override / "app" / "logging" / "api.yaml",
            "version: 1\ndisable_existing_loggers: false\n"
            "loggers:\n  qdash.test.override:\n    level: ERROR\n",
        )
        applied: list[dict[str, object]] = []
        monkeypatch.setattr(logging_config.logging.config, "dictConfig", applied.append)

        logging_config.setup_logging("api", log_file=str(tmp_path / "logs" / "api.log"))

        assert applied[0]["loggers"] == {"qdash.test.override": {"level": "ERROR"}}
