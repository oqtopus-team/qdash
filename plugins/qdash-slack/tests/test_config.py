"""Reading and validating the Slack settings."""

import logging

import pytest

from qdash_slack.config import (
    DEFAULT_EVENTS,
    DEFAULT_TIMEOUT_SECONDS,
    SlackPluginConfig,
    WebhookTarget,
    parse_webhook_url,
)
from qdash_slack.plugin import SUBSCRIBED_EVENTS

WEBHOOK = "https://hooks.slack.com/services/T000/B000/secret"


def test_default_events_announce_agents_but_not_every_success() -> None:
    assert set(SUBSCRIBED_EVENTS) >= DEFAULT_EVENTS
    assert {"agent.intervention", "agent.session", "task.failed"} <= DEFAULT_EVENTS
    assert not {"task.completed", "execution.started", "execution.completed"} & DEFAULT_EVENTS


def test_no_settings_disable_the_plugin() -> None:
    config = SlackPluginConfig.from_env({})

    assert config == SlackPluginConfig()
    assert config.is_enabled is False
    assert config.enabled_events == DEFAULT_EVENTS
    assert config.timeout_seconds == DEFAULT_TIMEOUT_SECONDS
    assert not config.posts("task.failed")


def test_from_env_reads_the_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QDASH_SLACK_WEBHOOK_URL", f"  {WEBHOOK}  ")
    monkeypatch.setenv("QDASH_SLACK_TIMEOUT_SECONDS", "2.5")

    config = SlackPluginConfig.from_env()

    assert config.webhook_url == WEBHOOK
    assert config.timeout_seconds == 2.5
    assert config.is_enabled


@pytest.mark.parametrize(
    ("env", "enabled"),
    [
        ({"QDASH_SLACK_WEBHOOK_URL": WEBHOOK}, True),
        ({"QDASH_SLACK_BOT_TOKEN": "xoxb-1", "QDASH_SLACK_CHANNEL_ID": "C1"}, True),
        ({"QDASH_SLACK_BOT_TOKEN": "xoxb-1"}, False),
        ({"QDASH_SLACK_CHANNEL_ID": "C1"}, False),
        ({"QDASH_SLACK_WEBHOOK_URL": "   "}, False),
    ],
)
def test_a_webhook_or_a_complete_bot_setting_enables_the_plugin(
    env: dict[str, str], enabled: bool
) -> None:
    assert SlackPluginConfig.from_env(env).is_enabled is enabled


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", DEFAULT_EVENTS),
        ("  ", DEFAULT_EVENTS),
        ("*", set(SUBSCRIBED_EVENTS)),
        (" * ", set(SUBSCRIBED_EVENTS)),
        ("task.completed", {"task.completed"}),
        ("task.failed, forum.post.created,", {"task.failed", "forum.post.created"}),
    ],
)
def test_events_setting_selects_events(raw: str, expected: set[str]) -> None:
    config = SlackPluginConfig.from_env({"QDASH_SLACK_EVENTS": raw})

    assert config.enabled_events == expected


@pytest.mark.parametrize("raw", ["task.started", "*,task.failed", "forum.post_created", "agent.*"])
def test_events_setting_rejects_unsupported_events(raw: str) -> None:
    with pytest.raises(ValueError, match="QDASH_SLACK_EVENTS lists unsupported events"):
        SlackPluginConfig.from_env({"QDASH_SLACK_EVENTS": raw})


def test_config_rejects_unsupported_events_directly() -> None:
    with pytest.raises(ValueError, match="Unsupported Slack plugin events"):
        SlackPluginConfig(enabled_events=frozenset({"execution.before_start"}))


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.slack.com/services/T000/B000/secret",
        "file:///etc/passwd",
        "ftp://hooks.slack.com/x",
        "hooks.slack.com/services/x",
        "https:///services/x",
        "HTTPS-ish://hooks.slack.com",
    ],
)
def test_webhook_url_must_be_https(url: str) -> None:
    with pytest.raises(ValueError, match="must be an https:// URL") as raised:
        SlackPluginConfig.from_env({"QDASH_SLACK_WEBHOOK_URL": url})

    assert url not in str(raised.value)


@pytest.mark.parametrize("raw", ["0", "-1", "nan", "inf", "soon"])
def test_timeout_must_be_a_positive_number(raw: str) -> None:
    with pytest.raises(ValueError, match="QDASH_SLACK_TIMEOUT_SECONDS must be"):
        SlackPluginConfig.from_env({"QDASH_SLACK_TIMEOUT_SECONDS": raw})


def test_credentials_stay_out_of_repr() -> None:
    config = SlackPluginConfig(webhook_url=WEBHOOK, bot_token="xoxb-secret", channel_id="C1")

    assert "secret" not in repr(config)
    assert "C1" in repr(config)


@pytest.mark.parametrize(
    "url",
    [
        "https://hooks.slack.com\uff0fservices\uff0fT\uff0fB\uff0fFAKE_SECRET",
        "https://hooks.slack.com:FAKE_SECRET/services/T/B/X",
        "https://hooks.slack.com:99999/services/FAKE_SECRET",
        "https://hooks.slack.com:0/services/FAKE_SECRET",
    ],
)
def test_malformed_webhook_url_is_rejected_without_revealing_it(url: str) -> None:
    with pytest.raises(ValueError, match="valid port") as raised:
        SlackPluginConfig.from_env({"QDASH_SLACK_WEBHOOK_URL": url})

    error = raised.value
    assert "FAKE_SECRET" not in str(error)
    assert error.__cause__ is None
    assert error.__context__ is None or error.__suppress_context__


def test_parse_webhook_url_returns_the_request_target() -> None:
    assert parse_webhook_url("https://hooks.slack.com:8443/services/T/B/X?a=1") == WebhookTarget(
        host="hooks.slack.com", port=8443, path="/services/T/B/X?a=1"
    )
    assert parse_webhook_url("https://hooks.slack.com") == WebhookTarget(
        host="hooks.slack.com", port=None, path="/"
    )


def test_plugin_config_overrides_the_environment() -> None:
    config = SlackPluginConfig.from_plugin_config(
        {"channel_id": "C42", "events": ["task.failed"], "timeout_seconds": 2},
        {"QDASH_SLACK_BOT_TOKEN": "xoxb-1", "QDASH_SLACK_CHANNEL_ID": "C01"},
    )

    assert config.bot_token == "xoxb-1"
    assert config.channel_id == "C42"
    assert config.enabled_events == {"task.failed"}
    assert config.timeout_seconds == 2.0
    assert config.is_enabled


def test_empty_plugin_config_reads_the_environment() -> None:
    environ = {"QDASH_SLACK_WEBHOOK_URL": WEBHOOK, "QDASH_SLACK_EVENTS": "*"}

    assert SlackPluginConfig.from_plugin_config({}, environ) == SlackPluginConfig.from_env(environ)


def test_an_explicit_empty_event_list_turns_every_event_off() -> None:
    environ = {"QDASH_SLACK_WEBHOOK_URL": WEBHOOK, "QDASH_SLACK_EVENTS": "task.failed"}

    config = SlackPluginConfig.from_plugin_config({"events": []}, environ)

    assert config.enabled_events == frozenset()
    assert config.is_enabled
    assert not config.posts("task.failed")


@pytest.mark.parametrize(
    ("plugin_config", "environ", "expected"),
    [
        ({}, {}, DEFAULT_EVENTS),
        ({"events": None}, {}, DEFAULT_EVENTS),
        ({}, {"QDASH_SLACK_EVENTS": ""}, DEFAULT_EVENTS),
        ({}, {"QDASH_SLACK_EVENTS": "   "}, DEFAULT_EVENTS),
        ({"events": ""}, {}, DEFAULT_EVENTS),
        # Unset in plugins.yaml, a non-empty variable applies; set there, plugins.yaml wins.
        ({}, {"QDASH_SLACK_EVENTS": "task.failed"}, {"task.failed"}),
        ({"events": ["agent.session"]}, {"QDASH_SLACK_EVENTS": "task.failed"}, {"agent.session"}),
        ({"events": "agent.session"}, {"QDASH_SLACK_EVENTS": "*"}, {"agent.session"}),
    ],
)
def test_unset_or_blank_events_keep_the_defaults(
    plugin_config: dict[str, object], environ: dict[str, str], expected: set[str]
) -> None:
    config = SlackPluginConfig.from_plugin_config(plugin_config, environ)

    assert config.enabled_events == expected


def test_error_details_are_off_by_default() -> None:
    assert SlackPluginConfig().include_error_details is False
    assert SlackPluginConfig.from_env({}).include_error_details is False
    assert SlackPluginConfig.from_plugin_config({}, {}).include_error_details is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("true", True),
        ("1", True),
        ("YES", True),
        ("on", True),
        ("false", False),
        ("0", False),
        ("", False),
    ],
)
def test_error_details_from_the_environment(raw: str, *, expected: bool) -> None:
    environ = {"QDASH_SLACK_INCLUDE_ERROR_DETAILS": raw}

    assert SlackPluginConfig.from_env(environ).include_error_details is expected
    assert SlackPluginConfig.from_plugin_config({}, environ).include_error_details is expected


@pytest.mark.parametrize(
    ("value", "environ", "expected"),
    [
        (True, {}, True),
        (False, {"QDASH_SLACK_INCLUDE_ERROR_DETAILS": "true"}, False),
        ("true", {}, True),
        (None, {"QDASH_SLACK_INCLUDE_ERROR_DETAILS": "true"}, True),
    ],
)
def test_error_details_from_plugins_yaml_take_precedence(
    value: object, environ: dict[str, str], *, expected: bool
) -> None:
    config = SlackPluginConfig.from_plugin_config({"include_error_details": value}, environ)

    assert config.include_error_details is expected


def test_a_malformed_error_details_setting_is_rejected_without_its_value() -> None:
    with pytest.raises(
        ValueError, match="QDASH_SLACK_INCLUDE_ERROR_DETAILS must be true or false"
    ) as info:
        SlackPluginConfig.from_env({"QDASH_SLACK_INCLUDE_ERROR_DETAILS": "maybe-secret"})
    assert "maybe-secret" not in str(info.value)
    with pytest.raises(ValueError, match="include_error_details must be true or false"):
        SlackPluginConfig.from_plugin_config({"include_error_details": "sometimes"}, {})


def test_plugin_config_rejects_unknown_settings() -> None:
    with pytest.raises(ValueError, match=r"Unknown Slack plugin settings \['channel'\]"):
        SlackPluginConfig.from_plugin_config({"channel": "C42"}, {})


def test_agent_events_go_to_the_agent_channel_when_one_is_set() -> None:
    shared = SlackPluginConfig(bot_token="xoxb-1", channel_id="C1")
    split = SlackPluginConfig.from_env(
        {
            "QDASH_SLACK_BOT_TOKEN": "xoxb-1",
            "QDASH_SLACK_CHANNEL_ID": "C1",
            "QDASH_SLACK_AGENT_CHANNEL_ID": " C-agent ",
        }
    )

    assert shared.channel_for("agent.intervention") == "C1"
    assert split.agent_channel_id == "C-agent"
    assert split.channel_for("agent.intervention") == "C-agent"
    assert split.channel_for("agent.session") == "C-agent"
    assert split.channel_for("task.failed") == "C1"


def test_plugin_config_sets_the_agent_channel() -> None:
    config = SlackPluginConfig.from_plugin_config(
        {"agent_channel_id": "C-experts"},
        {"QDASH_SLACK_BOT_TOKEN": "xoxb-1", "QDASH_SLACK_CHANNEL_ID": "C01"},
    )

    assert config.channel_for("agent.session") == "C-experts"
    assert config.channel_for("forum.post.created") == "C01"


@pytest.mark.parametrize(
    ("legacy", "replacement"),
    [
        ("SLACK_BOT_TOKEN", "QDASH_SLACK_BOT_TOKEN"),
        ("SLACK_CHANNEL_ID", "QDASH_SLACK_CHANNEL_ID"),
        ("SLACK_WEBHOOK_URL", "QDASH_SLACK_WEBHOOK_URL"),
        ("SLACK_AGENT_CHANNEL_ID", "QDASH_SLACK_AGENT_CHANNEL_ID"),
    ],
)
def test_only_legacy_variables_warn_that_slack_is_disabled(
    legacy: str, replacement: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="qdash_slack.config"):
        config = SlackPluginConfig.from_env({legacy: "legacy-secret-value"})
        SlackPluginConfig.from_plugin_config({}, {legacy: "legacy-secret-value"})

    assert not config.is_enabled
    warnings = [record.getMessage() for record in caplog.records]
    assert len(warnings) == 2
    assert all(f"{legacy} (now {replacement})" in message for message in warnings)
    assert "legacy-secret-value" not in caplog.text


def test_the_legacy_forum_channel_is_not_offered_a_rename(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="qdash_slack.config"):
        SlackPluginConfig.from_env({"SLACK_FORUM_CHANNEL_ID": "legacy-secret-value"})

    [message] = [record.getMessage() for record in caplog.records]
    assert "SLACK_FORUM_CHANNEL_ID has no QDASH_SLACK_* replacement" in message
    assert "QDASH_SLACK_FORUM_CHANNEL_ID" not in message
    assert "set QDASH_SLACK_WEBHOOK_URL, or QDASH_SLACK_BOT_TOKEN with QDASH_SLACK_CHANNEL_ID" in (
        message
    )
    assert "legacy-secret-value" not in caplog.text


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"SLACK_BOT_TOKEN": "  "},
        {"SLACK_BOT_TOKEN": "old", "QDASH_SLACK_WEBHOOK_URL": "https://hooks.slack.com/x"},
    ],
)
def test_no_legacy_warning_without_legacy_values_or_when_enabled(
    environ: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="qdash_slack.config"):
        SlackPluginConfig.from_env(environ)

    assert caplog.records == []
