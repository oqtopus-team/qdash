<img src="docs/public/images/oqtopus-logo.png" alt="OQTOPUS" width="100%" />

# QDash

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg?style=flat)](https://opensource.org/licenses/Apache-2.0)
[![Slack](https://img.shields.io/badge/Slack-OQTOPUS-pink.svg?logo=slack&style=flat)](https://join.slack.com/t/oqtopus/shared_invite/zt-3bpjb7yc3-Vg8IYSMY1m5wV3DR~TMSnw)
[![Documentation](docs/public/images/qdash-docs-badge.svg)](https://oqtopus-team.github.io/qdash/)

QDash is a web platform for running qubit calibration workflows, reviewing measurement results,
and tracking calibration parameters and their history. It follows a Bring Your Own Control (BYOC)
model: QDash ships with Qubex and runs on any lab control stack through standalone plugins built
on `qdash-plugin-sdk`.

<img src="docs/public/images/qdash-demo.gif" alt="QDash calibration demo" width="100%" />

[Watch the demo with sound](https://oqtopus-team.github.io/qdash/user-guide/what-is-qdash#demo)

## Start Here

- [Try QDash](https://oqtopus-team.github.io/qdash/user-guide/setup) with the Qubex emulator backend, then
  [run your first calibration](https://oqtopus-team.github.io/qdash/user-guide/first-calibration).
- [Connect hardware](https://oqtopus-team.github.io/qdash/user-guide/setup/qubex-backend) with the Qubex backend.
- [Bring your own control stack](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/)
  (BYOC): add a backend or calibration tasks as a plugin built on `qdash-plugin-sdk`.
- [Use QDash](https://oqtopus-team.github.io/qdash/user-guide/) to run workflows, review results, and share findings.
- [Develop QDash](https://oqtopus-team.github.io/qdash/developer-guide/) to change and test the code.

Read [System Updates](https://oqtopus-team.github.io/qdash/user-guide/system-updates) before upgrading.

## Citation

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.14277282.svg)](https://doi.org/10.5281/zenodo.14277282)

Use [CITATION.cff](./CITATION.cff) to cite QDash.

## Contact and License

Open a [GitHub issue](https://github.com/oqtopus-team/qdash/issues) or email
[oqtopus-team@googlegroups.com](mailto:oqtopus-team@googlegroups.com).
QDash is licensed under [Apache 2.0](./LICENSE).
