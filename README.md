<img src="docs/public/images/oqtopus-logo.png" alt="OQTOPUS" width="100%" />

# QDash

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg?style=flat)](https://opensource.org/licenses/Apache-2.0)
[![Slack](https://img.shields.io/badge/Slack-OQTOPUS-pink.svg?logo=slack&style=flat)](https://join.slack.com/t/oqtopus/shared_invite/zt-3bpjb7yc3-Vg8IYSMY1m5wV3DR~TMSnw)
[![Documentation](docs/public/images/qdash-docs-badge.svg)](https://oqtopus-team.github.io/qdash/)
[![Live Demo](docs/public/images/qdash-demo-badge.svg)](https://oqtopus-team.github.io/qdash/demo/)

QDash is an open-source platform for automating and managing qubit calibration. It brings
calibration workflows, measurement results, and parameter provenance together in one place.

<img src="docs/public/images/qdash-demo.gif" alt="QDash calibration demo" width="100%" />

[Try the live demo](https://oqtopus-team.github.io/qdash/demo/) (read-only, no setup required)

## Features

- **Workflow orchestration** — Define, schedule, and automate calibration workflows.
- **Measurement visualization** — Explore measurement results and monitor device performance over time.
- **Calibration provenance** — Track how calibration parameters are produced, updated, and used.
- **Extensibility** — Integrate existing control stacks and custom calibration routines through plugins.

## Bring Your Own Control

QDash follows a Bring Your Own Control (BYOC) model that separates calibration management from
hardware control.

Qubex ships as the default backend. Integrate other laboratory control stacks as standalone plugins
built on `qdash-plugin-sdk`.

![QDash architecture: the web UI, SDKs and CLI, and optional AI Agent call the QDash API; QDash core (API, Prefect workflow engine, and storage) and every plugin depend on the qdash-plugin-sdk contract, and core never imports a plugin; control backend plugins include qdash-qubex (default), qdash-qubex-emulator, qdash-qibocal-emulator, qdash-tergite-emulator, qdash-qm for Quantum Machines controllers, or your lab's own control stack, alongside extensions such as qdash-slack](docs/diagrams/qdash-overview-architecture.svg)

[Learn how to build a plugin](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/).

## Getting Started

To explore the interface before installing, open the
[live demo](https://oqtopus-team.github.io/qdash/demo/) (read-only snapshot from the 16-qubit Qubex
emulator). For development, follow [Local Development](#local-development). It requires only Git and
mise.

### Deploy with Docker Compose

Deploy QDash from a source checkout with Docker Compose. You need Git and Docker with Compose
v2.24.4 or later. Clone the repository and create `.env`:

```sh
git clone --branch main https://github.com/oqtopus-team/qdash.git
cd qdash
cp .env.example .env
```

Replace the example passwords in `.env`, including `QDASH_ADMIN_PASSWORD`.
The example selects `qubex` for real hardware. Before using it,
[prepare the Qubex configuration](https://oqtopus-team.github.io/qdash/user-guide/setup/qubex-backend/).
For simulation, set `DEFAULT_BACKEND="qubex_emulator"` in `.env` before building.
This includes the emulator plugin in both the API and worker images.

Then build and start the stack:

```sh
mkdir -p data/mongo/db data/postgres data/calib data/plugins/qubex config.d
docker compose -f compose.yaml -f deploy/compose.build.yaml up -d --build
```

`docker compose` without these files runs the published images instead of your source; see
[Run from a Source Checkout](https://oqtopus-team.github.io/qdash/user-guide/setup/#run-from-a-source-checkout).
[Operations](https://oqtopus-team.github.io/qdash/user-guide/operations/) covers updates, logs, and
stopping the stack.

With Python 3.10+, `./scripts/deploy.sh` (or `mise run deploy-local`) runs
the same stack after checking the configuration and pulling the configured knowledge repository, and
adds `compose.override.yaml` when that file exists. `./scripts/deploy.sh --tunnel` (or
`mise run deploy`) also starts the `tunnel` profile for
[remote access](https://oqtopus-team.github.io/qdash/user-guide/setup/#enable-remote-access).

Open http://localhost:5714 and sign in with `QDASH_ADMIN_USERNAME` and `QDASH_ADMIN_PASSWORD`
from `.env`.

Prebuilt container images are a preview in v1.12 for staged evaluation. Releases after v1.12 attach
`qdash-deploy_X.Y.Z.tar.gz`, a bundle of Compose files that runs the release's images with Docker
alone, without a checkout; see the [prebuilt image guide](./deploy/README.md). The images omit the
Qubex emulator, which needs the source build above.

- [Set up QDash](https://oqtopus-team.github.io/qdash/user-guide/setup/)
- [Run your first calibration](https://oqtopus-team.github.io/qdash/user-guide/first-calibration/)
- [Connect your hardware](https://oqtopus-team.github.io/qdash/user-guide/setup/qubex-backend/)

## Documentation

- [User Guide](https://oqtopus-team.github.io/qdash/user-guide/)
- [Developer Guide](https://oqtopus-team.github.io/qdash/developer-guide/)
- [System Updates](https://oqtopus-team.github.io/qdash/user-guide/system-updates/)

## Local Development

Install [mise](https://mise.jdx.dev/) to run QDash locally without Docker or a `.env` file.
Review [mise.toml](./mise.toml) and [mise/tasks/](./mise/tasks/) before running the bootstrap
script, which trusts `mise.toml`.

```sh
git clone --branch develop https://github.com/oqtopus-team/qdash.git
cd qdash
./scripts/bootstrap.sh
mise run dev
```

Open the printed URL and sign in with the temporary credentials. The **Local** project
includes `demo-16q`, a simulated 16-qubit chip on `qubex_emulator`. Open **Workflow** and run
`qubex_emulator_calibration` to calibrate all 16 qubits in parallel across MUXes 0–3.
Ctrl-C stops the instance and deletes its data.

Use `./scripts/bootstrap.sh --core` and `mise run dev-core` for a Core-only environment without
the demo chip or plugins. After each `git pull`, run `mise run sync` (or `mise run sync -- --core`
for Core only) to sync the pinned tools, Python and Bun dependencies, and Git hooks.

For persistent task development, run [`mise run lab`](https://oqtopus-team.github.io/qdash/developer-guide/setup/#persistent-lab).
Choose a named instance or create one; the default Lab backend, Qubex, targets real hardware.
Use `mise run lab -- --name lab` to reopen a named instance with hot reload, or manage named
instances with `qdash server list --all` and `qdash server start --name lab`.

See [Developer Setup](https://oqtopus-team.github.io/qdash/developer-guide/setup/) for
Core-only and DevContainer workflows.

## Contributing

We welcome bug reports, feature requests, and pull requests. See the
[contributing guide](./docs/CONTRIBUTING.md) for issue templates and pre-push checks.

## Citation

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.14277282.svg)](https://doi.org/10.5281/zenodo.14277282)

Use [CITATION.cff](./CITATION.cff) to cite QDash.

## Contact and License

Open a [GitHub issue](https://github.com/oqtopus-team/qdash/issues) or email
[oqtopus-team@googlegroups.com](mailto:oqtopus-team@googlegroups.com).

QDash is licensed under the [Apache License 2.0](./LICENSE).
