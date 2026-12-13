"""Settings of the Slack plugin, read from ``plugins.yaml`` and the environment.

The plugin posts through an incoming webhook when ``QDASH_SLACK_WEBHOOK_URL`` is set, and
otherwise through the Slack Web API when both ``QDASH_SLACK_BOT_TOKEN`` and
``QDASH_SLACK_CHANNEL_ID`` are set. With neither, the plugin does nothing. With the bot,
``QDASH_SLACK_AGENT_CHANNEL_ID`` sends the agent session and intervention events to a
channel of their own, such as one for a deployment-wide audience of experts. Each setting can
also be given under ``plugins: {slack: {config: ...}}`` in ``plugins.yaml``
(:meth:`SlackPluginConfig.from_plugin_config`), which takes precedence over the environment.
"""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from qdash_slack.plugin import SUBSCRIBED_EVENTS

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "AGENT_EVENTS",
    "ALL_EVENTS",
    "DEFAULT_EVENTS",
    "DEFAULT_TIMEOUT_SECONDS",
    "SlackPluginConfig",
    "WebhookTarget",
    "parse_webhook_url",
]

logger = logging.getLogger(__name__)

WEBHOOK_URL_ENV: Final = "QDASH_SLACK_WEBHOOK_URL"
BOT_AUTH_ENV: Final = "QDASH_SLACK_BOT_TOKEN"
CHANNEL_ID_ENV: Final = "QDASH_SLACK_CHANNEL_ID"
AGENT_CHANNEL_ID_ENV: Final = "QDASH_SLACK_AGENT_CHANNEL_ID"
EVENTS_ENV: Final = "QDASH_SLACK_EVENTS"
TIMEOUT_ENV: Final = "QDASH_SLACK_TIMEOUT_SECONDS"
INCLUDE_ERROR_DETAILS_ENV: Final = "QDASH_SLACK_INCLUDE_ERROR_DETAILS"

_TRUE_VALUES: Final = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES: Final = frozenset({"0", "false", "no", "off"})

ALL_EVENTS: Final = "*"
"""A ``QDASH_SLACK_EVENTS`` value that posts every event the plugin subscribes to."""

DEFAULT_EVENTS: Final = frozenset(
    {
        "task.failed",
        "parameters.updated",
        "forum.post.created",
        "forum.reply.created",
        "forum.status.changed",
        "agent.intervention",
        "agent.session",
    }
)
"""Events posted when ``QDASH_SLACK_EVENTS`` is unset or blank: every task completion and
execution would flood a channel, so successful tasks and executions are left out."""

AGENT_EVENTS: Final = frozenset({"agent.intervention", "agent.session"})
"""Events that go to the agent channel when one is configured."""

DEFAULT_TIMEOUT_SECONDS: Final = 5.0

LEGACY_ENV_RENAMES: Final = {
    "SLACK_BOT_TOKEN": BOT_AUTH_ENV,
    "SLACK_CHANNEL_ID": CHANNEL_ID_ENV,
    "SLACK_WEBHOOK_URL": WEBHOOK_URL_ENV,
    "SLACK_AGENT_CHANNEL_ID": AGENT_CHANNEL_ID_ENV,
}
"""Variables QDash read before the Slack plugin, mapped to the ``QDASH_SLACK_*`` replacement."""

LEGACY_FORUM_CHANNEL_ENV: Final = "SLACK_FORUM_CHANNEL_ID"
"""A pre-plugin variable with no replacement: Forum events post to the main channel."""

_PLUGIN_CONFIG_KEYS: Final = frozenset(
    {
        "webhook_url",
        "bot_token",
        "channel_id",
        "agent_channel_id",
        "events",
        "timeout_seconds",
        "include_error_details",
    }
)


@dataclass(frozen=True)
class WebhookTarget:
    """Where a webhook request goes: an HTTPS host, an optional port, and the request path."""

    host: str
    port: int | None
    path: str


def parse_webhook_url(url: str) -> WebhookTarget:
    """Split a webhook URL into its HTTPS host, port, and path.

    A webhook URL is a credential, so the error never includes the URL or any part of it, and
    the parser's own error, which quotes the input, is dropped from the exception chain.

    Raises:
        ValueError: ``url`` is not ``https://host[:port]/...`` with a port in 1..65535.
    """
    msg = f"{WEBHOOK_URL_ENV} must be an https:// URL with a host and a valid port"
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError(msg) from None
    host = parts.hostname
    if parts.scheme != "https" or host is None or host == "":
        raise ValueError(msg)
    if port is not None and not 1 <= port <= 65535:
        raise ValueError(msg)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    return WebhookTarget(host=host, port=port, path=path)


def _parse_events(raw: str | None) -> frozenset[str]:
    """Return the events ``QDASH_SLACK_EVENTS`` selects.

    Unset or blank selects :data:`DEFAULT_EVENTS`; ``*`` selects every subscribed event;
    otherwise a comma-separated list of subscribed event names.
    """
    if raw is None or not raw.strip():
        return DEFAULT_EVENTS
    names = {name.strip() for name in raw.split(",") if name.strip()}
    if names == {ALL_EVENTS}:
        return frozenset(SUBSCRIBED_EVENTS)
    unknown = sorted(names - set(SUBSCRIBED_EVENTS))
    if unknown:
        msg = (
            f"{EVENTS_ENV} lists unsupported events {unknown}; use {ALL_EVENTS!r} or a "
            f"comma-separated list of {list(SUBSCRIBED_EVENTS)}"
        )
        raise ValueError(msg)
    return frozenset(names)


def _plugin_events(value: object, env: Mapping[str, str]) -> frozenset[str]:
    """Return the events a ``plugins.yaml`` ``events`` setting selects.

    ``plugins.yaml`` takes precedence over ``QDASH_SLACK_EVENTS``, which applies only when
    ``events`` is unset. An explicit empty list turns every event off, which a joined list
    could not tell apart from a blank value.
    """
    if value is None:
        return _parse_events(env.get(EVENTS_ENV))
    if isinstance(value, (list, tuple)):
        if not value:
            return frozenset()
        return _parse_events(",".join(str(item) for item in value))
    return _parse_events(str(value))


def _warn_if_only_legacy_env(config: SlackPluginConfig, env: Mapping[str, str]) -> None:
    """Warn when Slack is off but the environment still sets the pre-plugin variables.

    Only the variable names are logged, never their values.
    """
    if config.is_enabled:
        return
    renamed = [
        f"{name} (now {replacement})"
        for name, replacement in LEGACY_ENV_RENAMES.items()
        if env.get(name, "").strip()
    ]
    hints: list[str] = []
    if renamed:
        hints.append(f"Rename {', '.join(renamed)}.")
    if env.get(LEGACY_FORUM_CHANNEL_ENV, "").strip():
        hints.append(
            f"{LEGACY_FORUM_CHANNEL_ENV} has no QDASH_SLACK_* replacement; Forum events post to "
            "the main channel."
        )
    if hints:
        logger.warning(
            "Slack notifications are disabled: the qdash-slack plugin reads only the "
            "QDASH_SLACK_* variables. %s To enable it, set %s, or %s with %s.",
            " ".join(hints),
            WEBHOOK_URL_ENV,
            BOT_AUTH_ENV,
            CHANNEL_ID_ENV,
        )


def _parse_flag(raw: object, name: str) -> bool:
    """Read an on/off setting: a YAML boolean, or ``1``/``true``/``yes``/``on`` and their
    opposites in any case. Unset or blank is off."""
    if isinstance(raw, bool):
        return raw
    if raw is None or not str(raw).strip():
        return False
    value = str(raw).strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    msg = f"{name} must be true or false"
    raise ValueError(msg)


def _parse_timeout(raw: str | None) -> float:
    if raw is None or not raw.strip():
        return DEFAULT_TIMEOUT_SECONDS
    try:
        return float(raw)
    except ValueError:
        msg = f"{TIMEOUT_ENV} must be a number of seconds, not {raw!r}"
        raise ValueError(msg) from None


@dataclass(frozen=True)
class SlackPluginConfig:
    """Where and what the Slack plugin posts.

    Attributes:
        webhook_url: Incoming webhook URL. Must use ``https://``. Takes precedence over the
            bot token.
        bot_token: Bot token for the Slack Web API; used with ``channel_id``.
        channel_id: Channel the bot posts to.
        agent_channel_id: Channel the bot posts the agent session and intervention events
            to; empty posts them to ``channel_id``. A webhook always posts to its own channel.
        enabled_events: Event types to post.
        timeout_seconds: Timeout of one Slack request, a positive finite number.
        include_error_details: Whether a ``task.failed`` message quotes the task's error
            text. Off by default: an error can carry a credential, such as a URL with a
            password, or private data, so the message only points to QDash for the details.

    The webhook URL and bot token are credentials, so they are left out of ``repr``.

    Raises:
        ValueError: The webhook URL is not ``https://``, an event is not one the plugin
            subscribes to, or the timeout is not a positive finite number.
    """

    webhook_url: str = field(default="", repr=False)
    bot_token: str = field(default="", repr=False)
    channel_id: str = ""
    agent_channel_id: str = ""
    enabled_events: frozenset[str] = DEFAULT_EVENTS
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    include_error_details: bool = False

    def __post_init__(self) -> None:
        """Validate the destination, events, and timeout."""
        if self.webhook_url:
            parse_webhook_url(self.webhook_url)
        unknown = sorted(self.enabled_events - set(SUBSCRIBED_EVENTS))
        if unknown:
            msg = f"Unsupported Slack plugin events {unknown}"
            raise ValueError(msg)
        timeout = self.timeout_seconds
        if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
            msg = f"{TIMEOUT_ENV} must be a positive number of seconds, not {timeout!r}"
            raise ValueError(msg)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> SlackPluginConfig:
        """Read the settings from ``environ``, by default the process environment.

        Raises:
            ValueError: A setting is malformed; see the class docstring.
        """
        env = os.environ if environ is None else environ
        config = cls(
            webhook_url=env.get(WEBHOOK_URL_ENV, "").strip(),
            bot_token=env.get(BOT_AUTH_ENV, "").strip(),
            channel_id=env.get(CHANNEL_ID_ENV, "").strip(),
            agent_channel_id=env.get(AGENT_CHANNEL_ID_ENV, "").strip(),
            enabled_events=_parse_events(env.get(EVENTS_ENV)),
            timeout_seconds=_parse_timeout(env.get(TIMEOUT_ENV)),
            include_error_details=_parse_flag(
                env.get(INCLUDE_ERROR_DETAILS_ENV), INCLUDE_ERROR_DETAILS_ENV
            ),
        )
        _warn_if_only_legacy_env(config, env)
        return config

    @classmethod
    def from_plugin_config(
        cls, config: Mapping[str, object], environ: Mapping[str, str] | None = None
    ) -> SlackPluginConfig:
        """Read ``plugins.yaml`` settings, falling back to the environment for each missing one.

        ``config`` may set ``webhook_url``, ``bot_token``, ``channel_id``,
        ``agent_channel_id``, ``events`` (a list or a comma-separated string, as in
        ``QDASH_SLACK_EVENTS``), ``timeout_seconds``, and ``include_error_details``. An
        explicit empty ``events`` list posts nothing; an empty string, like an empty
        ``QDASH_SLACK_EVENTS``, selects :data:`DEFAULT_EVENTS`.

        Raises:
            ValueError: A setting is malformed or unknown; see the class docstring.
        """
        unknown = sorted(set(config) - _PLUGIN_CONFIG_KEYS)
        if unknown:
            msg = f"Unknown Slack plugin settings {unknown}; use {sorted(_PLUGIN_CONFIG_KEYS)}"
            raise ValueError(msg)
        env = os.environ if environ is None else environ

        def setting(key: str, env_name: str) -> str | None:
            value = config.get(key)
            if value is None:
                return env.get(env_name)
            if isinstance(value, (list, tuple)):
                return ",".join(str(item) for item in value)
            return str(value)

        plugin_config = cls(
            webhook_url=(setting("webhook_url", WEBHOOK_URL_ENV) or "").strip(),
            bot_token=(setting("bot_token", BOT_AUTH_ENV) or "").strip(),
            channel_id=(setting("channel_id", CHANNEL_ID_ENV) or "").strip(),
            agent_channel_id=(setting("agent_channel_id", AGENT_CHANNEL_ID_ENV) or "").strip(),
            enabled_events=_plugin_events(config.get("events"), env),
            timeout_seconds=_parse_timeout(setting("timeout_seconds", TIMEOUT_ENV)),
            include_error_details=_parse_flag(
                config["include_error_details"]
                if config.get("include_error_details") is not None
                else env.get(INCLUDE_ERROR_DETAILS_ENV),
                "include_error_details",
            ),
        )
        _warn_if_only_legacy_env(plugin_config, env)
        return plugin_config

    @property
    def is_enabled(self) -> bool:
        """Whether a webhook, or a bot token with a channel, is configured."""
        return bool(self.webhook_url or (self.bot_token and self.channel_id))

    def posts(self, event_type: str) -> bool:
        """Whether the plugin is configured and posts events of ``event_type``."""
        return self.is_enabled and event_type in self.enabled_events

    def channel_for(self, event_type: str) -> str:
        """The channel the bot posts ``event_type`` to."""
        if event_type in AGENT_EVENTS and self.agent_channel_id:
            return self.agent_channel_id
        return self.channel_id
