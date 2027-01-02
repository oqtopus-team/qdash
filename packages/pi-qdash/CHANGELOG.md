# Changelog

## Unreleased

- Update calibration spec guidance and skills (`qdash-zx90-optimization`) to `spec_version: 4` with composable per-target filtering and explicit `Barrier` steps.

- System administrators can rank MCP tool calls and review trends for one project or all projects with `qdash_get_admin_mcp_usage_summary` and `qdash_get_admin_mcp_usage_timeseries`. Both reads require an explicit scope.

- Add the `qdash-feedback` skill with examples for drafting a researcher's suggestion after the task and sharing it only with their consent. The same skill is available through Skills over MCP and QDash resources.

- Remove the `task_note` query kind, since QDash no longer has standalone notes. Read the Forum threads about a task result instead.

- Add `qdash-research-insights` for optional workflow questions and read-only reviews of Research Insight posts. Agents share a single unsolicited prompt budget across feedback and research suggestions.

- Add `qdash-knowledge-sharing` to suggest Forum drafts for useful findings and `qdash-knowledge-distillation` to review discussions for Task Knowledge and Skill proposals. Both are available over MCP.

- Add `qdash_get_mcp_usage_summary`, a read-only tool with which a project's owners rank the MCP tools by errors, truncated results, oversized responses, calls, or largest response, each count with its denominator, and the `mcp-usage-review` skill, which leads from those counts and agents' reports to one reproduced problem and a verified change. `qdash_list_forum_posts` accepts `source` (`agent_feedback`), `label`, and `q`, and forum output shows a report's category, count, fingerprint, tools, versions, and clients, marked as untrusted data.

- Add `qdash_give_feedback`, which reports a problem with QDash itself, or with these tools, as a Forum thread. The user's own agent feedback mode in the project (`off`, `ask`, or `auto`) decides whether it is refused, shown for approval first, or posted; a host that cannot ask returns a draft instead. It redacts credentials before it sends, and tells the agent to continue its task when nothing is recorded. The tool policy adds `FEEDBACK_TOOL_NAMES` and the `feedback` remote tool kind, which a read-only remote MCP server offers too unless `enableFeedback` is false. `QDASH_MCP_FEEDBACK=0` leaves the tool out of pi. A host can add facts about the session's earlier tool calls (`FeedbackHost.sessionContext`), which the approval preview lists, and the answer says when QDash added the report to a thread already open for the same problem.

- Send no reviewed write once its call is cancelled: the paused-session check stops with the call's signal, and each write tool checks the signal again right before its request goes out (`throwIfWriteCancelled`).

- Let a remote MCP server offer writes: the tool policy adds `REMOTE_WAIT_TOOL_NAMES`, `REMOTE_REFUSED_WRITE_TOOL_NAMES`, `remoteToolKind`, and `isRemoteAllowedTool` (writes only with `enableWrites: true`, so a caller that passes nothing gets the read-only set), and `runHeadlessQDashTool` accepts a host write approval and an update callback.

- Let other hosts run the pi-qdash tools without pi: `collectQDashTools` and `runHeadlessQDashTool` (`extensions/tools/register-tools.ts`) return the same definitions the extension registers, with their `promptGuidelines`, and `runInQDashConnectionScope` (`extensions/lib/connection/connection-scope.ts`) gives each call its own connection and QDash context. The tool policy adds `REMOTE_READ_TOOL_NAMES`, the read-only tools a remote MCP server may offer.

- Read execution triage wiring from the covering cooldown itself, since QDash cooldown lists no longer carry wiring documents; a failed read is reported as a failed wiring part.

- Add `qdash_submit_triage_report`, which validates a triage's structured report: one finding per flagged qubit or coupling, classified by closed `cause` and `status` vocabularies read from a contract generated from QDash's datamodel. The bring-up skill classifies on the same two axes.

- Snapshot plan previews before CLI approval so later resolver mutations cannot change the approved content.

- Store validated pipeline proposals from Code Mode and run them by reference with a preserved approval preview.

- Add SDK-backed task-result summaries with bounded pagination and completeness diagnostics.

- Preserve execution reconciliation guidance when an SDK launch outcome is unknown.
- Allow custom tool hosts to supply SDK fetch and environment settings through `sdkSessionFactory`.

## [v0.1.10](https://github.com/oqtopus-team/pi-qdash/compare/v0.1.9...v0.1.10) - 2026-10-09

- feat: add calibration pipeline tools by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/30
- feat: publish beta builds from main by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/32
- feat: expose figures as image content by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/33
- chore: update qdash client beta by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/34
- fix: use correct QDash web routes by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/35
- feat: support a separate QDash web URL by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/36
- fix: remove retired AI review APIs and update qcaleval integration by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/37

## [v0.1.9](https://github.com/oqtopus-team/pi-qdash/compare/v0.1.8...v0.1.9) - 2026-10-06

- fix: make write tool guidance harness neutral by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/28

## [v0.1.8](https://github.com/oqtopus-team/pi-qdash/compare/v0.1.7...v0.1.8) - 2026-10-06

- fix: publish npm package with trusted publishing by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/26

## [v0.1.7](https://github.com/oqtopus-team/pi-qdash/compare/v0.1.6...v0.1.7) - 2026-10-06

- feat: add dedicated task knowledge tool by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/24

## [v0.1.6](https://github.com/oqtopus-team/pi-qdash/compare/v0.1.5...v0.1.6) - 2026-09-10

- feat: make investigations cooldown-aware by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/21
- chore: update qdash client to 1.9.11 by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/23

## [v0.1.5](https://github.com/oqtopus-team/pi-qdash/compare/v0.1.4...v0.1.5) - 2026-08-07

- feat: add generic timeseries comparison by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/18
- feat: upload local images to forum replies by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/17

## [v0.1.4](https://github.com/oqtopus-team/pi-qdash/compare/v0.1.3...v0.1.4) - 2026-07-28

- Add QCal evidence builder by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/15

## [v0.1.3](https://github.com/oqtopus-team/pi-qdash/compare/v0.1.2...v0.1.3) - 2026-07-26

- docs: prohibit direct main commits by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/9
- refactor: split extension helper modules by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/10
- refactor: extract wiring analysis helpers by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/11
- refactor: extract render helpers by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/12
- refactor: extract timeseries plot helpers by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/13
- refactor: extract forum render helpers by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/14

## [v0.1.2](https://github.com/oqtopus-team/pi-qdash/compare/v0.1.1...v0.1.2) - 2026-07-25

- feat: add calibration diagnosis skills by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/5
- docs: add fork development guide by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/7

## [v0.1.1](https://github.com/oqtopus-team/pi-qdash/compare/v0.1.0...v0.1.1) - 2026-07-24

- Update contributing guidelines and add agents documentation by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/3

## [v0.1.0](https://github.com/oqtopus-team/pi-qdash/commits/v0.1.0) - 2026-07-24

- feat: initialize pi-qdash extension with package.json, skills, and TypeScript configuration by @orangekame3 in https://github.com/oqtopus-team/pi-qdash/pull/1
