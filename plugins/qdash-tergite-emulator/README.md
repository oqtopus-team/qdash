# qdash-tergite-emulator

This experimental QDash plugin adds a `tergite_emulator` backend whose calibration tasks run
[Tergite Tuner](https://github.com/tergite/tergite-tuner) nodes in its official dummy
measurement mode. Each task calls `tergite_tuner.run_node()` with `MeasurementMode.dummy` for
one node and one qubit: Tergite compiles the node's schedule for a dummy Qblox cluster
(with quantify-scheduler in tergite-tuner 2026.10, qblox-scheduler in 2026.12), replaces the
acquisitions with the node's model data, fits them with its own analysis, and the task writes
the fitted values to QDash. Nothing touches hardware.

The plugin imports only `qdash.plugin_sdk` from QDash and registers through the
`qdash.plugins` entry point. Its manifest (`qdash_tergite_emulator.manifest:MANIFEST`) declares no
capabilities, so the API treats the backend as database-only: no configuration tree, parameter
YAML write-back, or wiring file. The manifest labels the backend `Tergite emulator`, names the
package as a source the Agent may read, and contributes the Workflow Editor template in
`qdash_tergite_emulator/templates/`.

## Try it with Docker Compose

[`deploy/compose.yaml`](deploy/compose.yaml) in this directory adds this backend to the prebuilt
QDash stack as the default, with an API image that lists its template
(`qdash-tergite-emulator-api`) and a `tergite-worker` service on the published
`qdash-tergite-emulator-worker` image. It is `linux/amd64` only and runs under emulation on an
arm64 host. It is a single file that needs no checkout and builds nothing. Download it next to the
stack's `compose.yaml` and `.env`, prepared as [the deploy
guide](../../deploy/README.md#try-an-emulator-plugin-backend) describes (`QDASH_VERSION=beta`),
and start the stack with it:

```bash
curl -fsSLO https://raw.githubusercontent.com/oqtopus-team/qdash/develop/deploy/compose.tergite-emulator.yaml
docker compose -f compose.yaml -f compose.tergite-emulator.yaml up -d
```

The downloaded file is an identical copy of this directory's overlay. In a checkout, run the
overlay from the repository root instead, over the root `compose.yaml`:

```bash
docker compose -f compose.yaml -f plugins/qdash-tergite-emulator/deploy/compose.yaml up -d
```

To run the rest of the stack from source, name `-f deploy/compose.build.yaml` before the overlay
and add `--build`; `api` and the backend's worker still run the published images. Use one backend
overlay at a time. The overlay's inline `plugins.yaml` replaces `./config.d` as the configuration
override directory of `api` and the workers, so no file there takes effect on them while the
overlay is in use.

`QDASH_VERSION` tags the published images, such as `beta`, `latest`, or `1.13.0`. The wheels
that `deploy/compose.build.yaml` builds take their optional PEP 440 version, such as
`1.13.0+local`, from `QDASH_WHEEL_VERSION` instead.

To run local changes to the plugin, build both images under the names the overlay pulls, from
the repository root, and start the stack again; `docker compose up -d` uses an image that is
already present:

```bash
docker build --build-arg QDASH_API_IMAGE=ghcr.io/oqtopus-team/qdash-api:beta \
  -f plugins/qdash-tergite-emulator/Dockerfile.api \
  -t ghcr.io/oqtopus-team/qdash-tergite-emulator-api:beta plugins/qdash-tergite-emulator
docker build --build-arg QDASH_WORKER_BASE=ghcr.io/oqtopus-team/qdash-worker-base-py313:beta \
  -t ghcr.io/oqtopus-team/qdash-tergite-emulator-worker:beta plugins/qdash-tergite-emulator
```

`Dockerfile.api` adds the package without its `worker` extra to `qdash-api` (set
`QDASH_API_IMAGE` to build on another API image); [Build the worker image](#build-the-worker-image)
describes the worker.

## Python versions and environments

QDash supports Python `>=3.11,<3.14`. The base package requires Python `>=3.11` and does not
depend on tergite-tuner, so the API can discover the backend and list its tasks on any of them.
The `worker` extra pins `tergite-tuner>=2026.10.0,<2027`, which requires Python
`>=3.13,<3.14`, so only a Python 3.13 worker runs the tasks.

| Environment | Python | Installs | What works |
| --- | --- | --- | --- |
| QDash API, or a worker that does not run these tasks | 3.11 to 3.13 | QDash and `qdash-tergite-emulator` (no extra) | Plugin discovery, the AST task catalog, `plugins.yaml` wiring, and the tests on the in-memory Tergite double |
| QDash workflow worker | 3.13 | QDash and `qdash-tergite-emulator[worker]` | Everything above, plus the tasks on real tergite-tuner 2026.10 or later in dummy mode |

tergite-tuner 2026.6.0, the last release for Python 3.12, is not supported: it keeps the device
state in an external Redis server with Lua scripting and has no dummy dataset for the T1 node.

### Dependencies shared with QDash

The figures in this section were measured with tergite-tuner 2026.10.0; 2026.12 replaces
quantify-scheduler with qblox-scheduler, so its package set differs. In a Python 3.13
environment from `uv sync --locked --python 3.13 --all-groups --all-packages`, installing the
extra adds about 90 packages (tergite-tuner, quantify-scheduler 0.22.3,
quantify-core 0.8.1, qblox-instruments 0.14.2, qcodes 0.49.0, xarray, h5netcdf, lmfit) and keeps
QDash's numpy, pydantic, netCDF4, matplotlib, and scipy versions. tergite-tuner pins two shared
packages below what QDash's lockfile resolves:

| Package | Locked by QDash | With the extra | Pin in tergite-tuner 2026.10.0 | Environment |
| --- | --- | --- | --- | --- |
| networkx | 3.7 | 3.4.2 | `networkx~=3.4.2` | with or without the `qubex` extra |
| scikit-learn | 1.9.1 | 1.5.2 | `scikit-learn~=1.5.2` | with the `qubex` extra (qubex requires `scikit-learn>=1.0`) |

Both downgraded versions satisfy every other installed requirement, including qubex's
`networkx>=2.7` and `scikit-learn>=1.0`, and the plugin's tests and the `qdash-qubex` and
`qdash-qubex-emulator` test suites pass in a Python 3.13 environment with the `qubex` extra and
this extra installed together. `uv pip install` changes the environment outside the lockfile, so
a later `uv sync` restores networkx and scikit-learn and removes the extra; reinstall it after
each sync.

## Install

In the API environment, or any environment that does not run the tasks:

```bash
uv pip install -e plugins/qdash-tergite-emulator
```

In a Python 3.13 QDash workflow worker environment:

```bash
UV_PROJECT_ENVIRONMENT=.venv-py313 uv sync --locked --python 3.13 --all-groups --all-packages
uv pip install --python .venv-py313/bin/python -e 'plugins/qdash-tergite-emulator[worker]'
```

Add `--all-extras` (or `--extra qubex`) to the sync for a worker that also runs the Qubex
backends. Connecting the backend without tergite-tuner, as on a Python 3.11 or 3.12 worker,
raises an `ImportError` that names the extra.

## Build the worker image

The `Dockerfile` in this directory builds a Python 3.13 QDash worker for the backend from this
directory alone. It starts from `ghcr.io/oqtopus-team/qdash-worker-base-py313:latest` (QDash's
worker base on Python 3.13), installs the package with its `worker` extra into the image's
virtual environment, and sets `QDASH_WORKER_ROLE=backend` and `QDASH_WORK_POOL=tergite-pool`.

The image is `linux/amd64` only, and the `Dockerfile` selects that platform on any host, so it
runs under emulation on an arm64 machine. quantify-core, which tergite-tuner 2026.10 installs,
requires PyQt5, which has no Linux arm64 wheels, and the Qblox dummy cluster assembles each
program with qblox-instruments' `q1asm_linux`, an x86-64 binary. To build on a local base from a
QDash checkout, build that base for `linux/amd64` too:

```bash
docker build --platform linux/amd64 --target worker-base --build-arg PYTHON_VERSION=3.13 \
  -t qdash-worker-base:local-py313 .
docker build --build-arg QDASH_WORKER_BASE=qdash-worker-base:local-py313 \
  -t qdash-tergite-emulator:local plugins/qdash-tergite-emulator
docker run --rm qdash-tergite-emulator:local \
  python -c "import qdash_tergite_emulator, tergite_tuner; print('ok')"
```

Set `work_pool: tergite-pool` on the backend in `config/app/plugins.yaml`, and run the image
next to the main worker as the
[deployment guide](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/deployment-and-diagnostics/)
describes.

## Configure

The entry point registers the backend. To set options or group its tasks, add it to
`config/app/plugins.yaml`:

```yaml
backends:
  tergite_emulator:
    description: "Tergite Tuner dummy mode (experimental)"
    options:
      save_plot: true
      keep_data_files: false
    tasks:
      One Qubit:
        - CheckResonatorSpectroscopy
        - CheckQubitSpectroscopy
        - CheckRabi
        - CheckRamsey
        - CheckT1
```

QDash merges these `options` into each run's `backend_options`, and a run's own
`backend_options` override them key by key. Unknown keys and wrong types are rejected.

| Option | Default | Meaning |
| --- | --- | --- |
| `cluster_mode` | `dummy` | Tergite measurement mode. Only `dummy` is accepted. |
| `device_config` | generated | Path to a Tergite `device_config.toml`. |
| `cluster_config` | generated | Path to a Qblox hardware compilation config (JSON). |
| `node_config` | built in | Path to a Tergite `node_config.toml`. |
| `qubit_map` | see below | QDash qid to Tergite qubit name, such as `{"0": "q16"}`. |
| `save_plot` | `true` | Save Tergite's analysis plot as each task's PNG figure. |
| `keep_data_files` | `false` | Keep Tergite's run folders (HDF5 dataset, plots, log, `results.json`). |
| `data_dir` | temporary | Folder for Tergite's run folders. |

Tergite names a qubit `q` followed by digits. An unmapped numeric qid becomes `q` plus two
digits (`"0"` is `q00`, `"6"` is `q06`), and a qid that is already a Tergite name passes
through. Any other qid needs a `qubit_map` entry.

Without `device_config`, each run generates a device with the target qubit and its resonator.
The dummy models place the resonator at `VNA_frequency` and the qubit at `VNA_f01_frequency`,
so qubit `qNN` gets deterministic priors from a 20-slot comb: the resonator at
`6.0 GHz + 50 MHz × (NN mod 20)` and the qubit at `4.2 GHz + 80 MHz × (NN mod 20)`. The other
element defaults (`rxy.duration = 28 ns`, readout pulse and integration times) come from
Tergite's `device_config.example.toml`. Without `cluster_config`, each run wires the qubit to
its own dummy QCM-RF and QRM-RF modules, with local oscillators just above the priors. A user
`device_config` must contain every qubit the tasks run on, and a user `cluster_config` must
wire them.

## Run a dummy calibration

With a chip of the `tergite_emulator` backend in the database, the Workflow Editor offers the
**Tergite Emulator Calibration** template (`tergite_emulator_calibration`, category `testing`).
The plugin ships it in `qdash_tergite_emulator/templates/` with its `templates.json` index, and
the API lists it from `GET /api/flows/templates` for deployments on the `tergite_emulator`
backend. It runs `CheckResonatorSpectroscopy`, `CheckQubitSpectroscopy`, `CheckRabi`,
`CheckRamsey`, and `CheckT1` in order on each qubit, scheduled by MUX like a hardware run. With neither `mux_ids` nor `qids`, it
calibrates `MUX_IDS = [0, 1, 2, 3]`, all 16 qubits of a 16-qubit, 4-MUX chip, which the
execution dialog shows as the default targets. The default `execution_mode` is
`parallel_by_mux`: the MUXes run in parallel and the qubits of one MUX run one after another.
`mux_ids` (with `exclude_qids`) selects MUXes and takes precedence over `qids`, which selects
qubits. Pass `tasks` to rerun a subset.

Running the tasks needs a Python 3.13 worker with the extra installed. Any flow that selects the
backend runs the same tasks on a chip of the `tergite_emulator` backend, for example:

```python
from qdash.calibration import OneQubit, QubitTargets, TaskCall
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context


@calibration_flow(session_name="Tergite Dummy Bring-up")
def tergite_bringup(username: str, chip_id: str, project_id: str | None = None):
    context = resolve_calib_context(
        username, chip_id, project_id=project_id, backend="tergite_emulator"
    )
    session = CalibrationSession.from_context(context)
    return session.run(
        targets=QubitTargets(qids=["0", "6"]),
        steps=[
            OneQubit(
                step_id="bringup",
                tasks=[
                    TaskCall(name="CheckResonatorSpectroscopy"),
                    TaskCall(name="CheckQubitSpectroscopy"),
                    TaskCall(name="CheckRabi"),
                    TaskCall(name="CheckRamsey"),
                    TaskCall(name="CheckT1"),
                ],
            )
        ],
    )
```

## Tasks

| Task | Tergite node | Inputs | Outputs |
| --- | --- | --- | --- |
| `CheckResonatorSpectroscopy` | `resonator_spectroscopy` | none | `readout_frequency` (GHz) |
| `CheckQubitSpectroscopy` | `qubit_01_spectroscopy` | `readout_frequency` | `qubit_frequency` (GHz) |
| `CheckRabi` | `rabi_oscillations` | `readout_frequency`, `qubit_frequency` | `pi_amplitude` (a.u.), `pi_duration` (ns) |
| `CheckRamsey` | `ramsey_correction` | the four above | `qubit_frequency` (GHz), refined |
| `CheckT1` | `t1` | the four above | `t1` (μs) |

The parameter names, units, and descriptions match the Qubex tasks, so results from either
backend land on the same metrics. The sweeps are Tergite's defaults for each node; a
`node_config` file can change node settings such as reset durations and spectroscopy amplitude.

Each task returns one `FigureArtifact` with Tergite's PNG (when `save_plot` is on) and a Plotly
JSON figure of `|S21|` against the node's main sweep, one trace per value of any other sweep.
Each task also saves the complex S21 and its sweeps, in Tergite units, as a `PreFitRawData`
NetCDF artifact before postprocessing.

## Provenance and units

QDash owns the calibration state. The task resolves its inputs from the QDash database in
`resolve_inputs` (keeping every stored input even when another required one is missing, so QDash
input overrides can supply the rest), checks them in `prepare_run`, and in `run` supplies them,
converted to Tergite units, as the qubit's Tergite device state and runs the node under one
process-wide lock, so a concurrent task on the same qubit cannot swap in its own values. The
state covers `clock_freqs:readout`, `clock_freqs:f01`, `rxy:amp180`, and `rxy:duration`. Every run
starts a fresh Tergite session from those values, so a node never sees state an earlier run
left behind, and the session never calls `tune_device`.

Conversions happen only in `qdash_tergite_emulator/units.py`: GHz and Hz for frequencies, ns
and s for pulse durations. Tergite's T1 analysis already stores `t1_time` in μs, so T1 passes
through unchanged. Bools, NaN, and infinity are rejected in both directions.

`pi_duration` is not fitted: it is the `rxy.duration` the Rabi sweep used. Tergite takes it
from a `rabi_oscillations` override in the node config, else a stored `pi_duration`, else the
device config; when none sets it, the transmon's built-in default (20 ns in tergite-tuner
2026.10 and 2026.12) is recorded. `CheckRamsey` writes Tergite's corrected `clock_freqs:f01`,
the stored qubit frequency plus the detuning it measured.

A task rejects its result with `validation_error`, and stores no output, when the node records
`not_calibrated` or no status for the qubit, or a value it stored is missing, not finite, or not
positive. The figure and raw data are still saved. A task whose required input is not stored
fails in `resolve_inputs`, and a node run without its upstream values fails when the scheduler cannot
compile its schedule.

## Dummy mode and real hardware

Dummy data come from fixed models, not from a simulated transmon: the resonator and qubit sit
exactly at the device priors, the Rabi pi amplitude is always 0.5, Ramsey always finds a
200 kHz detuning, and T1 is always 60 μs. The QDash inputs decide which schedules compile and
which values Ramsey corrects, not what the models return. Use this backend to exercise QDash
flows, provenance, and figures with Tergite's real compilation and analysis code, not to
evaluate calibration quality.

The plugin never drives hardware: `cluster_mode` accepts only `dummy`. Running Tergite on a
real Qblox cluster needs the cluster's IP address, a measured device config, and a cluster
config that matches its wiring, and is out of scope.

## Known limitations

- Nodes run one at a time per process, across every backend instance, because Tergite opens
  its dummy cluster and `lab_ic` instrument coordinator under process-global QCoDeS names; a
  process-wide lock serializes the runs.
- Tasks run one qubit at a time; batch execution is not supported.
- Only the five one-qubit nodes above are wrapped. Couplers and two-qubit nodes are not.
- Stored frequencies far from the device priors (beyond the Qblox IF range of a few hundred
  MHz) fail to compile; supply a `device_config` and `cluster_config` that match the chip.
- tergite-tuner pins networkx and scikit-learn below QDash's lockfile (see
  [Dependencies shared with QDash](#dependencies-shared-with-qdash)), and `uv sync` undoes the
  extra, so reinstall it after every sync of the worker environment.
- Qblox's dummy transport writes `tmp.q1asm` and `tmp.hex` into the current directory, so each
  run changes the process's working directory to its own run folder while it holds the lock.
  Code on other threads that relies on the working directory during a run sees that folder.
  A relative `data_dir` is resolved when the backend connects.

## Develop

The tests replace the Tergite session with an in-memory double, so they run in the default
QDash development environment (Python 3.11 from mise) without tergite-tuner. From the
repository root:

```bash
mise exec -- env PYTHONPATH=plugins/qdash-tergite-emulator/src \
  uv run --no-sync pytest plugins/qdash-tergite-emulator/tests -q
mise exec -- uv run --no-sync ruff check plugins/qdash-tergite-emulator
mise exec -- sh -c 'cd plugins/qdash-tergite-emulator && uv run --project ../.. --no-sync ty check --python ../../.venv src tests'
```

`tests/test_real_tergite.py` runs the tasks on real tergite-tuner in dummy mode and is skipped
without it; its QDash factory and task loader test also needs the QDash server. Run the whole
suite in a Python 3.13 QDash environment with the extra, then remove it:

```bash
UV_PROJECT_ENVIRONMENT=.venv-py313 uv sync --locked --python 3.13 --all-groups --all-packages
uv pip install --python .venv-py313/bin/python -e 'plugins/qdash-tergite-emulator[worker]'
.venv-py313/bin/python -m pytest plugins/qdash-tergite-emulator/tests -q
rm -rf .venv-py313
```

The real-Tergite tests also run with only the plugin SDK, without the QDash server; the tests
that need it skip themselves:

```bash
uv run --no-project --python 3.13 --with pytest \
  --with-editable sdks/plugin-python \
  --with-editable 'plugins/qdash-tergite-emulator[worker]' \
  pytest plugins/qdash-tergite-emulator/tests/test_real_tergite.py \
    plugins/qdash-tergite-emulator/tests/test_tergite_emulator_conformance.py \
    plugins/qdash-tergite-emulator/tests/test_backend.py \
    plugins/qdash-tergite-emulator/tests/test_tasks.py \
    plugins/qdash-tergite-emulator/tests/test_units.py
```

`backend/runtime.py` is the only module that imports `tergite_tuner`, `xarray`, or
`matplotlib`, and `tests/test_backend.py` checks that every plugin module outside `templates/`
imports only `qdash.plugin_sdk` from QDash. The flow template is user flow source the worker
runs, so it imports the public flow authoring API (`qdash.calibration` and `qdash.workflow`)
instead, and no plugin module imports it. `tests/test_flow_template.py` checks the template's
tasks, backend, and default targets.
