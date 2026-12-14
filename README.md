<img src="docs/public/images/oqtopus-logo.png" alt="OQTOPUS" width="100%" />

# QDash

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg?style=flat)](https://opensource.org/licenses/Apache-2.0)
[![Slack](https://img.shields.io/badge/Slack-OQTOPUS-pink.svg?logo=slack&style=flat)](https://join.slack.com/t/oqtopus/shared_invite/zt-3bpjb7yc3-Vg8IYSMY1m5wV3DR~TMSnw)
[![Documentation](docs/public/images/qdash-docs-badge.svg)](https://oqtopus-team.github.io/qdash/)

QDash is an open-source platform for automating and managing qubit calibration. It brings
calibration workflows, measurement results, and parameter provenance together in one place.

<img src="docs/public/images/qdash-demo.gif" alt="QDash calibration demo" width="100%" />

[Watch the demo with sound](https://oqtopus-team.github.io/qdash/user-guide/what-is-qdash/#demo)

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

[Learn how to build a plugin](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/).

## Getting Started

Try QDash with the Qubex emulator — no quantum hardware required. With Docker running, download
a release's deployment files (replace `X.Y.Z` with a release from
[GitHub Releases](https://github.com/oqtopus-team/qdash/releases)):

```sh
mkdir -p ~/qdash && cd ~/qdash
curl -fsSLO https://raw.githubusercontent.com/oqtopus-team/qdash/vX.Y.Z/deploy/compose.yaml
curl -fsSL -o .env https://raw.githubusercontent.com/oqtopus-team/qdash/vX.Y.Z/deploy/.env.example
mkdir -p mongo_data/data/db postgres_data calib_data qubex-config config
```

In `.env`, set `QDASH_VERSION=X.Y.Z` and replace every `change-me` value with a unique password;
the example already selects the Qubex emulator (`DEFAULT_BACKEND="qubex_emulator"`). Then start QDash from prebuilt images:

```sh
docker compose up -d
```

Open http://localhost:5714 and sign in with `QDASH_ADMIN_USERNAME` and `QDASH_ADMIN_PASSWORD`
from `.env`.

Deployment from prebuilt images (`deploy/compose.yaml`) is a preview in v1.12: use it to evaluate
QDash with the Qubex emulator. For production and laboratory hardware, deploy from a source
checkout: clone the repository and run `task deploy-local` or `task deploy`.

- [Set up QDash](https://oqtopus-team.github.io/qdash/user-guide/setup/)
- [Run your first calibration](https://oqtopus-team.github.io/qdash/user-guide/first-calibration/)
- [Connect your hardware](https://oqtopus-team.github.io/qdash/user-guide/setup/qubex-backend/)

## Documentation

- [User Guide](https://oqtopus-team.github.io/qdash/user-guide/)
- [Developer Guide](https://oqtopus-team.github.io/qdash/developer-guide/)
- [System Updates](https://oqtopus-team.github.io/qdash/user-guide/system-updates/)

## Citation

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.14277282.svg)](https://doi.org/10.5281/zenodo.14277282)

Use [CITATION.cff](./CITATION.cff) to cite QDash.

## Contact and License

Open a [GitHub issue](https://github.com/oqtopus-team/qdash/issues) or email
[oqtopus-team@googlegroups.com](mailto:oqtopus-team@googlegroups.com).

QDash is licensed under the [Apache License 2.0](./LICENSE).
