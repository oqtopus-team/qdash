"""QDash plugin that posts lifecycle events to Slack.

The plugin publishes ``qdash_slack.plugin:PLUGIN`` through the ``qdash.plugins`` entry point.
Its hook does nothing until a Slack destination is configured; see
:class:`qdash_slack.config.SlackPluginConfig`.
"""
