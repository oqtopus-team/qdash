# Repository Scripts

This directory holds repository automation: scripts that `Taskfile.yaml`, CI workflows, or
pre-commit hooks run, and generators whose output is committed. Scripts here must not need a
running QDash deployment unless their name and docstring say so. Operator and calibration
utilities that talk to a deployment or a chip belong in [`src/tools/`](../src/tools/README.md).

| Script | Run by |
| --- | --- |
| `ci.sh` | Backend and Frontend CI, mise setup and checks, `check_fast.py`, and Taskfile wrappers (`--list` prints its tasks; Bash 3.2) |
| `check_fast.py`, `check_resources.py`, `check_bun_deps.py` | `mise run check`, `task check-fast`, `ci.sh`, CI |
| `check_betterleaks_version.sh`, `scan_local_leaks.sh`, `scan_staged_leaks.sh` | `ci.sh check`, pre-commit |
| `code_quality_local.py` | `task code-quality-local`, weekly Code Quality workflow |
| `generate_deploy_bundle.py` | `task generate-deploy-bundle` (`--sync-deploy` writes the standalone Compose files in `deploy/`), `task check-deploy-bundle` (`--check`) in `task check`, `task check-core`, and CI, and the release workflow (`--archive` packs `qdash-deploy_X.Y.Z.tar.gz`; stdlib only) |
| `check_deploy_config.py` | `deploy.sh`, `task deploy-image`, `task deploy-local-emulator` (stdlib only, before anything starts) |
| `deploy.sh` | `mise run deploy` and `task deploy` (`--tunnel`), `mise run deploy-local` and `task deploy-local`, or by hand (checks the configuration, pulls the task knowledge, then runs `compose.sh`) |
| `source_compose.py` | `task deploy-local-emulator`, `task restart-api`, `task restart-worker`, `task build-api`, `task build-workflow`, `compose.sh` (stdlib only; `docker compose` on the source-build stack, with the checked-out commit as `QDASH_BUILD_REVISION`) |
| `compose.sh` | `deploy.sh`, `mise run compose`, `mise run build`, `mise run restart-api`, `mise run restart-worker`, or by hand (wrapper around `source_compose.py`) |
| `knowledge-pull.sh`, `run_with_compose_env.py` | `task knowledge-pull`, `deploy.sh`; the second runs the first with the settings it needs from the env files Compose reads |
| `check-upgrade.sh` | `task check-upgrade`, `mise run check-upgrade`, or by hand before an upgrade (bash only; read-only unless `--fix` is passed to rewrite safe `.env` changes) |
| `migrate-layout.sh` | `task migrate-layout`, `mise run migrate-layout`, or by hand in a checkout or a prebuilt `deploy/` directory (bash only) |
| `dist_manifest.py` | `ci.sh` build tasks |
| `pytest_shard.py` | Backend CI test shards |
| `generate_task_catalog.py`, `generate_triage_report_contract.py`, `generate_python_client_models.py`, `generate_python_sdk.py` | `task generate` |
| `codegen/` | Shared code generation options (`python_options.py`) and the SDK codegen check (`validate_sdk.py`, `task check-sdk-codegen-quality`) |
| `check_plugin_sdk_api.py` | `task check-plugin-sdk-api` (`--check` against the committed `sdks/plugin-python/api_baseline.json`), `task check`, Backend CI, client release workflow |
| `check_plugin_sdk_api.py --check --base-ref <base>`, `check_frozen_plugin_fixtures.py --base-ref <base>` | Run by hand; base-commit plugin compatibility guards, disabled in CI while the plugin system is experimental |
| `scaffold_plugin.py`, `plugin_template/` | `task scaffold-plugin`; the script renders the `*.tmpl` files of `plugin_template/`, which mirror the generated package, and `tests/infra/test_scaffold_plugin.py` checks its output |
| `generate_demo_snapshot.py` | `demo-snapshot-weekly.yml`, which stores the `demo-snapshot` artifact that `deploy-pages.yml` builds the demo from; `deploy-pages.yml` itself when no usable artifact exists or a manual run sets `refresh_demo_snapshot`; starts its own server on the `qubex_emulator` simulator, or records the server `--base-url` names |
| `generate_topology.py` | Topology files ([square lattice topology](../docs/src/content/docs/developer-guide/architecture/square-lattice-topology.mdx)) |
| `fetch_task_figures.py`, `export_issue_knowledge.py` | Documentation and knowledge exports, run by hand |
| `benchmark_chip_queries.py` | Query performance benchmarks, run by hand |

Tests for these scripts live in `tests/scripts/`.
