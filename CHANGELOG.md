# Changelog

QDash release notes cover changes to calibration workflows, deployments, and daily use.

## Unreleased

If `rename-check-ef-chevron-to-adaptive-v1` is pending, apply it before running the new
fixed-sweep `CheckEFChevron` or the **Qubit Health Check** template. The migration stops
when it detects fixed-sweep history because some references store only the task name.

## 1.11.0

QDash 1.11.0 introduces calibration sessions, renames Copilot surfaces to Agent, and ships
self-contained Python and TypeScript SDKs. It also expands agent-guided calibration, spectroscopy
analysis, and bring-up workflows.

### Breaking changes and upgrade requirements

#### MongoDB 9.0 upgrade reminder

> [!WARNING]
> **If your deployment has not yet upgraded MongoDB to 9.0**, complete the upgrade before
> QDash v1.12.0. QDash v1.11.0 keeps `MONGO_VERSION` configurable in `.env`, while QDash v1.12.0
> will pin the MongoDB image to 9.0 in `compose.yaml`. Updating after that pin takes effect
> without migrating data first can prevent MongoDB from starting.

Before deploying QDash v1.11.0, set or keep `MONGO_VERSION` in `.env` at the exact MongoDB release
currently running. Then schedule a maintenance window to upgrade to MongoDB `9.0.8` or later and
set feature compatibility version (FCV) `9.0` by following the
[MongoDB upgrade guide](docs/user-guide/mongodb-upgrade.md). QDash does not upgrade MongoDB
automatically.

#### Copilot renamed to Agent

Copilot configuration paths, environment variables, and API routes now use `agent` naming:

- Move custom files from `config/copilot/` to `config/agent/`.
- Rename `QDASH_COPILOT_PROFILE` to `QDASH_AGENT_PROFILE`. If you set `COPILOT_CONFIG_PATH`,
  rename it to `AGENT_CONFIG_PATH` and point it at the moved file.
- Update external clients calling `/copilot/` to `/agent/`; old routes have no aliases.

Saved chats and instructions remain intact. See
[System Updates](docs/user-guide/system-updates.md#prepare-the-update).

#### Coordinated upgrade for calibration sessions

Calibration runs are now grouped into calibration sessions. For the first deployment with
calibration sessions, stop new requests and external writers, let running work finish, and replace
all API instances, UI, `agent-runtime`, and workers with v1.11.0 together before reopening access.
Mixed versions can ignore session or retry fields and start unrecorded work. Follow the
[coordinated upgrade and rollback procedure](docs/user-guide/operations.md#upgrade-calibration-session-support).

#### Self-contained SDKs and profile configuration

The Python and TypeScript SDKs are now self-contained packages with shared TOML profile
configuration:

- If your `config.toml` still uses nested `[profiles.<name>]` tables, back it up and change headers
  such as `[profiles.local]` to top-level `[local]` tables (keeping `default_profile` before the
  tables) before using the updated SDK or standalone `pi-qdash`. See
  [Python SDK profiles](docs/reference/clients/python.md#profiles).
- When both `config.toml` and `config.ini` exist, standalone `pi-qdash` prefers `config.toml`
  for file-based connections. Verify the active project with `/qdash-config` before starting a
  calibration, and keep `config.ini` for legacy clients.

Back up the stopped `agent-runtime-state` volume before upgrading `agent-runtime` if you want to
preserve rollback compatibility for saved conversations.

### Agent and collaboration highlights

- Run bounded [agent calibrations](docs/user-guide/agent-calibration.md) with automatic Forum
  intervention threads, slash skill commands, and guided ZX90 optimization.
- Follow agent progress updates, work history, and live chat turns across windows, share agent chat
  snapshots within projects, and download chat transcripts.
- Reanalyze spectroscopy results offline with inline figures, expose calibration builders in Code
  Mode, and select DeepSeek models alongside unavailable-model filtering.
- Upgrade the Pi runtime to 1.7.0 with image fitting support.

### Workflow and calibration highlights

- Group calibration runs into automatic calibration sessions with unified **Execution** navigation
  and session audit views.
- Publish transmon energy metrics from FH chevron, add scoped CR and ZX90 parameter controls, and
  export readout classifiers as NetCDF artifacts.
- Execute reviewed calibration plans by reference, create chips from existing configuration in the
  UI, and align the Prefect server image with `3.9.5`.

## 1.10.0

QDash 1.10.0 introduces explicit task calls, project-shared calibration state, and a Pi-based
AI runtime. It also improves execution planning, result inspection, and parameter provenance.

### Breaking changes and upgrade requirements

#### Workflow authoring

Old flows cannot run unchanged with the new workflow syntax. **After deployment**, either
create a new flow from a [current template](docs/user-guide/creating-workflows.md), or enable
[AI assistance](docs/user-guide/setup/ai.md) and update an existing flow:

1. Open the flow's file on the **Workflow** page.
2. In the AI chat on the right, ask: **“Rewrite this workflow using the latest syntax.”**
3. Review the proposed changes, select **Apply to editor**, and save the flow. Test it on the
   Fake backend before running it on hardware.

The new syntax uses explicit `TaskCall` objects and per-call settings. See
[Task Calls](docs/developer-guide/workflow/task-calls.md).

#### AI configuration

Copilot now uses the Pi-based `agent-runtime`, started by the standard Compose stack.
Replace the former shared model and `review.yaml` configuration with
`config/copilot/chat.yaml` and `config/copilot/evaluation.yaml`. Configure the
`OPENAI_COMPATIBLE_BASE_URL_*` and `OPENAI_COMPATIBLE_API_KEY_*` environment variables separately
for `CHAT` and `EVALUATION`; custom base URLs include `/v1`. Calibrations can run without AI.
See [AI setup](docs/user-guide/setup/ai.md) and
[model configuration](docs/developer-guide/agent/model-configuration.md) (documents the current
`config/agent/` layout).

For an existing Pi deployment, back up the stopped `agent-runtime-state` volume before upgrading:
conversation migrations can prevent an older runtime from reading it.

#### MongoDB pinning and automatic calibration migration

> [!IMPORTANT]
> **Before QDash deployment**, set `MONGO_VERSION` in `.env` to the actual MongoDB version
> currently running. **After QDash v1.10.0 deployment**, upgrade MongoDB to 9.0 by following
> the [MongoDB upgrade guide](docs/user-guide/mongodb-upgrade.md), including its required
> intermediate versions and feature compatibility version (FCV) steps. QDash does not upgrade
> MongoDB automatically.

Back up existing data before deployment; see [System Updates](docs/user-guide/system-updates.md).
Calibration data migrates automatically during deployment.

#### Calibration writes and result history

A saved measurement is distinct from an accepted calibration value. Normal workflow calls write
calibration values by default; single-task quick runs default to measurement-only.
Use `update_calibration_parameters=False` to retain results without replacing accepted values
or later tasks' inputs. Accepted updates also attempt Qubex file synchronization; a file-sync
failure does not roll back the database update.

Review result write-status labels and use **Calibration DB → Modify parameters** for reviewed
manual imports. See [data and provenance](docs/user-guide/data-and-provenance.md) and the
[frequency parameter policy](docs/developer-guide/workflow/frequency-parameter-policy.md)
when updating custom flows.

- **Service access:** Caddy now publishes the shared `UI_PORT` entry point; direct API and Prefect
  connections use `/api` and `/prefect`, and databases no longer publish host ports.
  See [direct service access](docs/user-guide/system-updates.md#check-direct-service-access).

### Workflow highlights

- Plan directed coupling targets or validated manual rounds, and preview execution before running.
  See [manual rounds](docs/user-guide/manual-execution-rounds.md).
- Override targets per run, organize saved workflows, and explore expanded Chevron and EF/GEF tasks.
- Test workflows without hardware using the [Fake backend](docs/user-guide/first-calibration.md).

### AI highlights

- Investigate execution logs and results with contextual chat and a persistent workspace.
- Evaluate plots from the chip view with separate [evaluation progress](docs/user-guide/ai-evaluations.md).
- Use [agent calibration](docs/user-guide/agent-calibration.md) with scoped targets, action budgets,
  candidate validation, and explicit commits of accepted results.

### Data and collaboration highlights

- Share project calibration state while retaining execution attribution and project permissions.
- Follow parameter **Lineage** and inspect call identities, parameter changes, and figure previews.
- Review project activity, upcoming runs, and calibration coverage from Home and dashboards.

The release change set is tracked in [PR #1527](https://github.com/oqtopus-team/qdash/pull/1527).
