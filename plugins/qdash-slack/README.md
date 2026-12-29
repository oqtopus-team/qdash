# qdash-slack

`qdash-slack` is an optional QDash plugin that posts lifecycle events to Slack: calibration
executions and tasks, parameter updates made outside a task run, Forum threads, replies, and
status changes, and agent sessions and the interventions in which an agent asks an expert for
help. It is the only way QDash posts to Slack: QDash core has no Slack code or settings and
announces these events only through plugin hooks. It is also the reference plugin for an
external integration. It imports nothing from QDash except
[`qdash-plugin-sdk`](../../sdks/plugin-python/README.md), and it does nothing until a Slack
destination is configured.

## Install

The plugin is the `slack` extra of the root `qdash` project; the extra also installs the plugin's `bot` extra, which adds `slack-sdk` for
posting with a bot token. The default API and worker images install it. In this workspace,
`uv sync --all-packages` already installs it. Outside the workspace:

```bash
uv pip install "qdash-slack[bot]"
```

## Configure

Give each setting under the plugin's `config` in `config/app/plugins.yaml`, or as an environment
variable of the API and the workflow worker, the processes that emit events. A `plugins.yaml`
value takes precedence over the variable. Keep the webhook URL and the bot token in their
variables rather than in the file.

Example `config/app/plugins.yaml` entry:

```yaml
plugins:
  slack:
    config:
      channel_id: C0123456789
      agent_channel_id: C0987654321
      events: [task.failed, forum.post.created, agent.intervention, agent.session]
```

| `config` key | Variable | Default | Meaning |
| --- | --- | --- | --- |
| `webhook_url` | `QDASH_SLACK_WEBHOOK_URL` | unset | Incoming webhook URL. Must start with `https://`. Used first when set. |
| `bot_token` | `QDASH_SLACK_BOT_TOKEN` | unset | Bot token for `chat.postMessage`. Used with the channel ID when no webhook is set. |
| `channel_id` | `QDASH_SLACK_CHANNEL_ID` | unset | Channel the bot posts to. |
| `agent_channel_id` | `QDASH_SLACK_AGENT_CHANNEL_ID` | unset | Channel the bot posts `agent.intervention` and `agent.session` to; unset posts them to `channel_id`. A webhook always posts to its own channel. |
| `events` | `QDASH_SLACK_EVENTS` | `task.failed,parameters.updated,forum.post.created,forum.reply.created,forum.status.changed,agent.intervention,agent.session` | Events to post: a list, or a comma-separated string. `*` posts every subscribed event, including `task.completed`, `execution.started`, and `execution.completed`. Unset or blank uses the default; an explicit empty list, `events: []`, posts nothing. |
| `timeout_seconds` | `QDASH_SLACK_TIMEOUT_SECONDS` | `5` | Timeout of one Slack request, a positive number. |
| `include_error_details` | `QDASH_SLACK_INCLUDE_ERROR_DETAILS` | `false` | Whether a `task.failed` message quotes the task's error text: `true` or `false` (`1`/`0`, `yes`/`no`, and `on`/`off` also work). |

Set `enabled: false` under `plugins.slack` to turn the plugin off without uninstalling it.
`events: []` keeps the plugin loaded but posts no event. An empty `QDASH_SLACK_EVENTS`, an
empty string, or an unset `events` posts the default events instead.

A `task.failed` message names the task, target, backend, and execution, and points to QDash
for the error. The error text can carry a credential, such as a URL with a password, or private
data, so the message quotes it only when `include_error_details` is `true`. Turn it on only when
everyone in the channel may read task errors.

Everyone in the channel that receives `agent.intervention` sees the project, chip, targets,
reason, and question of every project's intervention, with a link to its QDash page. Point
`agent_channel_id` at a channel meant for a deployment-wide audience of experts. The message
never carries log output or the expert's guidance.

Forum posts, replies and status changes link to the original thread in its project.
Forum and agent links use the API's public URL. Set `CLIENT_URL` to the address Slack
readers use to reach QDash. A link that is not a plain
`http://` or `https://` URL is left out of the message.

With no webhook and no complete bot setting, the hook returns without doing anything. A
malformed setting, such as an `http://` webhook URL, an unknown event name, or an unknown
`config` key, makes the hook fail to load; QDash logs the error and keeps running.

## How it plugs in

The package publishes one `PluginSpec` through the `qdash.plugins` entry point:

```toml
[project.entry-points."qdash.plugins"]
slack = "qdash_slack.plugin:PLUGIN"
```

The spec contributes the hook `slack-events`, whose target `qdash_slack.hook:SlackEventHook`
subscribes to `execution.started`, `execution.completed`, `task.completed`, `task.failed`,
`parameters.updated`, `forum.post.created`, `forum.reply.created`, `forum.status.changed`,
`agent.intervention`, and `agent.session`. Its `config_schema`,
`qdash_slack.config:SlackPluginConfig.from_plugin_config`, validates the `plugins.yaml` config.
QDash imports the hook module only when it first emits one of those events, builds the hook
with that config, and calls its `on_event` method in the emitting thread. The hook only
formats the message there and queues it for one daemon thread, which posts in emission order,
so a slow Slack never holds up a calibration task or an API request. At most 100 messages wait
at a time; further ones are dropped with a warning, except that an `agent.intervention` alert
replaces the oldest queued message of another event. When the API shuts down or the worker exits,
QDash calls the hook's `close`, which waits up to 5 seconds for queued messages to be posted and
logs a warning with the number of messages left unsent if it runs out of time.

A post that fails transiently (HTTP 429 or 5xx, or a network error) is retried up to 2 times,
after 1 and then 2 seconds, or after the longer `Retry-After` delay Slack asks for. Other failures, such as HTTP 403 or 404, are not retried. Closing the hook cuts a
retry wait short and gives up on that message. A post that still fails is logged by the
plugin's `qdash_slack.hook` logger, without the webhook URL or token, and never stops the task
or request that emitted the event: QDash keeps the record of every event, and Slack only points
to it.

The plugin reads only the `QDASH_SLACK_*` variables. If Slack is not configured but a variable
from before the plugin is set, the plugin logs a warning naming it. Rename `SLACK_BOT_TOKEN`,
`SLACK_CHANNEL_ID`, `SLACK_WEBHOOK_URL`, and `SLACK_AGENT_CHANNEL_ID` to their `QDASH_SLACK_*`
forms. `SLACK_FORUM_CHANNEL_ID` has no replacement: Forum events post to the main channel, so
set `QDASH_SLACK_WEBHOOK_URL`, or `QDASH_SLACK_BOT_TOKEN` with `QDASH_SLACK_CHANNEL_ID`.

Check that QDash sees the plugin:

```bash
uv run python -m qdash.common.plugins doctor --check-modules
```

## Develop

```bash
uv run pytest plugins/qdash-slack/tests
cd plugins/qdash-slack && uv run --project ../.. ty check src tests
```
