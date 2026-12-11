"""The qdash-plugin-sdk conformance kit accepts the Slack plugin's spec.

The spec module must not import the hook, its config model, or the Slack client; QDash imports
them only when it first delivers an event to the hook.
"""

from __future__ import annotations

from qdash.plugin_sdk.testing import assert_plugin_entry_point_isolation, assert_valid_plugin_spec
from qdash_slack.plugin import PLUGIN

FORBIDDEN = ("slack_sdk", "qdash_slack.config", "qdash_slack.formatter", "qdash_slack.hook")


def test_spec_and_its_targets_are_valid() -> None:
    assert_valid_plugin_spec(PLUGIN, check_references=True)


def test_entry_point_stays_light() -> None:
    module = assert_plugin_entry_point_isolation(
        "qdash_slack.plugin:PLUGIN", extra_forbidden_prefixes=FORBIDDEN
    )

    assert module.PLUGIN is PLUGIN
