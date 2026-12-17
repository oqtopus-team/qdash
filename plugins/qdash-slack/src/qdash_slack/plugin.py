"""The ``qdash.plugins`` spec of the Slack plugin.

This module imports only the plugin SDK. QDash imports the hook module named by the
``target`` the first time it emits an event the hook subscribes to.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import HookSpec, PluginSpec

REQUIRED_SDK_API_VERSION: Final[str] = "1.0.0"
"""The ``qdash-plugin-sdk`` contract this plugin was built against, as a literal.

Raise it only when the plugin adopts a newer contract. Its backends and manifests inherit it.
"""

SUBSCRIBED_EVENTS: Final = (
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
)
"""Every event the hook receives; ``QDASH_SLACK_EVENTS`` narrows which ones are posted."""

PLUGIN: Final = PluginSpec(
    id="slack",
    name="QDash Slack Event Notifications",
    version="0.1.0",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    description=(
        "Posts calibration, parameter, Forum, and agent session and intervention events to Slack."
    ),
    config_schema="qdash_slack.config:SlackPluginConfig.from_plugin_config",
    hooks=(
        HookSpec(
            name="slack-events",
            target="qdash_slack.hook:SlackEventHook",
            events=SUBSCRIBED_EVENTS,
        ),
    ),
)
