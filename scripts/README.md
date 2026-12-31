# Repository Scripts

This directory holds repository automation: scripts that mise tasks, CI workflows, or
pre-commit hooks run, and generators whose output is committed. Scripts here must not need a
running QDash deployment unless their name and docstring say so.

`mise tasks` lists the common host entrypoints from `mise.toml` and `mise/tasks/*.toml`.
`ci.sh` and `generate.sh` hold the full set of granular tasks (`./scripts/ci.sh --list` and
`./scripts/generate.sh --list`). On the host, run them with `mise exec -- ./scripts/ci.sh <name>`
or `mise exec -- ./scripts/generate.sh <name>`. The DevContainer has no mise, so run
`./scripts/ci.sh <name>` or `./scripts/generate.sh <name>` directly there.

| Script | Run by |
| --- | --- |
| `bootstrap.sh` | First-time host setup and `mise run sync` (trusts `mise.toml`, installs locked tools, workspace dependencies, and Git hooks; pass `--core` for Core only without plugins) |
| `ci.sh` | Backend and Frontend CI, the setup, test, lint, check, and docs tasks of mise, `check_fast.py`, or by hand (`--list` prints its tasks; Bash 3.2) |
| `generate.sh` | `mise run generate`, or directly as `mise exec -- ./scripts/generate.sh <name>` (`--list` prints its tasks; Bash 3.2). It regenerates the committed catalogs, OpenAPI document, clients, SDKs, and Compose files; the matching checks are in `ci.sh` |
| `check_fast.py`, `check_resources.py`, `check_bun_deps.py` | `mise run check`, `mise run check-fast`, `ci.sh`, CI |
| `check_betterleaks_version.sh`, `scan_local_leaks.sh`, `scan_staged_leaks.sh` | `ci.sh check`, pre-commit |
| `code_quality_local.py` | By hand (`python3 scripts/code_quality_local.py`), weekly Code Quality workflow |
| `generate_deploy_bundle.py` | `generate.sh generate-deploy-bundle` (`--sync-deploy` writes the standalone Compose files in `deploy/`), `ci.sh check-deploy-bundle` (`--check`) in `mise run check-full`, `mise run check-core`, and CI, and the release workflow (`--archive` packs `qdash-deploy_X.Y.Z.tar.gz`; stdlib only) |
| `check_deploy_config.py` | `deploy.sh`, or by hand (`python3 scripts/check_deploy_config.py --prebuilt` before starting published images; stdlib only) |
| `deploy.sh` | `mise run deploy` (`--tunnel`), `mise run deploy-local`, or by hand (for the Qubex emulator, `DEFAULT_BACKEND=qubex_emulator ENV=dev-fake ./scripts/deploy.sh`; checks the configuration, pulls the task knowledge, then runs `compose.sh`) |
| `source_compose.py` | `compose.sh` (stdlib only; `docker compose` on the source-build stack, with the checked-out commit as `QDASH_BUILD_REVISION`) |
| `compose.sh` | `deploy.sh`, `mise run compose`, `mise run build`, or by hand (wrapper around `source_compose.py`) |
| `knowledge-pull.sh`, `run_with_compose_env.py` | `deploy.sh`, or by hand (`python3 scripts/run_with_compose_env.py KNOWLEDGE_REPO_URL GITHUB_USER GITHUB_TOKEN -- sh scripts/knowledge-pull.sh`); the second runs the first with the settings it needs from the env files Compose reads |
| `check-upgrade.sh` | `mise run check-upgrade`, or by hand before an upgrade (`bash scripts/check-upgrade.sh`; bash only; read-only unless `--fix` is passed to rewrite safe `.env` changes and append the variables missing from `.env.example` as comments) |
| `migrate-layout.sh` | By hand in a checkout or a prebuilt `deploy/` directory (`bash scripts/migrate-layout.sh`; bash only) |
| `dist_manifest.py` | `ci.sh` build tasks |
| `pytest_shard.py` | Backend CI test shards |
| `generate_plugin_catalog.py`, `generate_task_catalog.py`, `generate_triage_report_contract.py`, `generate_python_client_models.py`, `generate_python_sdk.py` | `generate.sh` |
| `codegen/` | Shared code generation options (`python_options.py`) and the SDK codegen check (`validate_sdk.py`, `ci.sh check-sdk-codegen-quality`) |
| `check_plugin_sdk_api.py` | `ci.sh check-plugin-sdk-api` (`--check` against the committed `sdks/plugin-python/api_baseline.json`), `mise run update-plugin-sdk-api-baseline`, `mise run check-full`, Backend CI, client release workflow |
| `check_plugin_sdk_api.py --check --base-ref <base>`, `check_frozen_plugin_fixtures.py --base-ref <base>` | Run by hand; base-commit plugin compatibility guards, disabled in CI while the plugin system is experimental |
| `scaffold_plugin.py`, `plugin_template/` | By hand (`uv run python scripts/scaffold_plugin.py`); the script renders the `*.tmpl` files of `plugin_template/`, which mirror the generated package, and `tests/infra/test_scaffold_plugin.py` checks its output |
| `generate_demo_snapshot.py` | `demo-snapshot-weekly.yml`, which stores the `demo-snapshot` artifact that `deploy-pages.yml` builds the demo from; `deploy-pages.yml` itself when no usable artifact exists or a manual run sets `refresh_demo_snapshot`; starts its own server on the `qubex_emulator` simulator, or records the server `--base-url` names |
| `generate_topology.py` | Topology files ([square lattice topology](../docs/src/content/docs/developer-guide/architecture/square-lattice-topology.mdx)) |
| `fetch_task_figures.py` | Task knowledge figures for the documentation, run by hand |
| `benchmark_chip_queries.py` | Query performance benchmarks, run by hand |
| `benchmark_netcdf_preview.py` | NetCDF artifact preview benchmark on generated files, run by hand (`uv run python scripts/benchmark_netcdf_preview.py`); needs no server or data |

Tests for these scripts live in `tests/scripts/`.
