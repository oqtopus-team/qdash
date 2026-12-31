"""The plugin spec, and what importing the plugin's modules loads."""

import json
import subprocess
import sys
import tomllib
from pathlib import Path

from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, PluginSpec
from qdash.plugin_sdk.compatibility import check_sdk_api_compatibility, is_sdk_api_compatible
from qdash_slack.plugin import PLUGIN, REQUIRED_SDK_API_VERSION, SUBSCRIBED_EVENTS

PLUGIN_ROOT = Path(__file__).resolve().parents[1]

LOADED_MODULES_PROBE = """
import importlib, json, sys
importlib.import_module(sys.argv[1])
print(json.dumps(sorted(
    name for name in sys.modules
    if name.startswith(("qdash_slack", "qdash.", "slack_sdk")) or name == "qdash"
)))
"""


def _loaded_after_import(module: str) -> list[str]:
    completed = subprocess.run(
        [sys.executable, "-c", LOADED_MODULES_PROBE, module],
        capture_output=True,
        text=True,
        check=True,
    )
    return [str(name) for name in json.loads(completed.stdout)]


def test_plugin_spec_contributes_one_hook() -> None:
    assert isinstance(PLUGIN, PluginSpec)
    assert (PLUGIN.id, PLUGIN.version, PLUGIN.sdk_api_version) == (
        "slack",
        "0.1.0",
        REQUIRED_SDK_API_VERSION,
    )
    assert PLUGIN.backends == ()
    assert PLUGIN.target_planners == ()
    (hook,) = PLUGIN.hooks
    assert hook.name == "slack-events"
    assert hook.target == "qdash_slack.hook:SlackEventHook"
    assert hook.events == SUBSCRIBED_EVENTS
    assert set(SUBSCRIBED_EVENTS) == {
        "execution.started",
        "execution.completed",
        "task.completed",
        "task.failed",
        "parameters.updated",
        "forum.post.created",
        "forum.reply.created",
        "forum.status.changed",
        "agent.intervention",
        "agent.session",
    }


def test_plugin_pins_a_literal_sdk_api_version() -> None:
    assert REQUIRED_SDK_API_VERSION == "1.0.0"
    assert PLUGIN.sdk_api_version is not None
    assert is_sdk_api_compatible(PLUGIN.sdk_api_version, current=PLUGIN_SDK_API_VERSION)


def test_plugin_is_compatible_with_the_installed_sdk() -> None:
    check_sdk_api_compatibility(
        PLUGIN.sdk_api_version, plugin_name=PLUGIN.id, current=PLUGIN_SDK_API_VERSION
    )


def test_entry_point_names_the_plugin_spec() -> None:
    config = tomllib.loads((PLUGIN_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert config["project"]["entry-points"]["qdash.plugins"] == {
        "slack": "qdash_slack.plugin:PLUGIN"
    }
    assert config["project"]["dependencies"] == ["qdash-plugin-sdk"]


def test_importing_the_spec_does_not_import_the_hook() -> None:
    loaded = _loaded_after_import("qdash_slack.plugin")

    assert "qdash_slack.hook" not in loaded
    assert "qdash_slack.formatter" not in loaded
    assert not [name for name in loaded if name.startswith("slack_sdk")]


def test_the_hook_loads_only_the_plugin_sdk_from_qdash() -> None:
    loaded = _loaded_after_import("qdash_slack.hook")

    qdash_modules = [name for name in loaded if name == "qdash" or name.startswith("qdash.")]
    assert "qdash_slack.hook" in loaded
    assert [name for name in qdash_modules if not name.startswith("qdash.plugin_sdk")] == ["qdash"]
    assert not [name for name in loaded if name.startswith("slack_sdk")]
