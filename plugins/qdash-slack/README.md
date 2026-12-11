# qdash-slack

`qdash-slack` is an optional QDash plugin that posts lifecycle events to a Slack channel: failed
and completed calibration tasks, parameter updates made outside a task run, and new Forum
posts. It is the reference plugin for an external integration. It imports nothing from QDash
except [`qdash-plugin-sdk`](../../sdks/plugin-python/README.md), and it does nothing until a
Slack destination is configured.

QDash's built-in Slack notifications (`SlackNotificationService` and the agent intervention
notifier) are separate and keep working whether or not this plugin is installed.

## Install

The plugin is the `slack` extra of the root `qdash` project. In this workspace,
`uv sync --all-packages` already installs it. To post with a bot token instead of a webhook,
also install the `bot` extra, which adds `slack-sdk`:

```bash
uv pip install "qdash-slack[bot]"
```

## Configure

Set these variables in the environment of the API and the workflow worker, the processes
that emit events.

| Variable | Default | Meaning |
| --- | --- | --- |
| `QDASH_SLACK_WEBHOOK_URL` | unset | Incoming webhook URL. Must start with `https://`. Used first when set. |
| `QDASH_SLACK_BOT_TOKEN` | unset | Bot token for `chat.postMessage`. Used with `QDASH_SLACK_CHANNEL_ID` when no webhook is set. |
| `QDASH_SLACK_CHANNEL_ID` | unset | Channel the bot posts to. |
| `QDASH_SLACK_EVENTS` | `task.failed,parameters.updated,forum.post.created` | Comma-separated events to post. `*` posts all four, including `task.completed`. Unset or blank uses the default. |
| `QDASH_SLACK_TIMEOUT_SECONDS` | `5` | Timeout of one Slack request, a positive number. |

With no webhook and no complete bot setting, the hook returns without doing anything. A
malformed setting, such as an `http://` webhook URL or an unknown event name, makes the hook
fail to load; QDash logs the error and keeps running.

## How it plugs in

The package publishes one `PluginSpec` through the `qdash.plugins` entry point:

```toml
[project.entry-points."qdash.plugins"]
slack = "qdash_slack.plugin:PLUGIN"
```

The spec contributes the hook `slack-events`, whose target `qdash_slack.hook:SlackEventHook`
subscribes to `task.completed`, `task.failed`, `parameters.updated`, and `forum.post.created`.
QDash imports the hook module only when it first emits one of those events, builds the hook
without arguments, and calls its `on_event` method in the emitting thread. The hook only
formats the message there and queues it for one daemon thread, which posts in emission order,
so a slow Slack never holds up a calibration task or an API request. At most 100 messages wait
at a time; further ones are dropped with a warning. Messages still queued when the process exits
are lost rather than delaying the exit. A failed post is logged by the plugin's
`qdash_slack.hook` logger, without the webhook URL or token, and never stops the task or request
that emitted the event.

Check that QDash sees the plugin:

```bash
uv run python -m qdash.common.plugins doctor --check-modules
```

## Develop

```bash
uv run pytest plugins/qdash-slack/tests
cd plugins/qdash-slack && uv run --project ../.. ty check src tests
```
