"""Run every test with no Slack settings in the environment, whatever the shell exports."""

import pytest

_SETTINGS = (
    "QDASH_SLACK_WEBHOOK_URL",
    "QDASH_SLACK_BOT_TOKEN",
    "QDASH_SLACK_CHANNEL_ID",
    "QDASH_SLACK_EVENTS",
    "QDASH_SLACK_TIMEOUT_SECONDS",
)


@pytest.fixture(autouse=True)
def _no_slack_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _SETTINGS:
        monkeypatch.delenv(name, raising=False)
