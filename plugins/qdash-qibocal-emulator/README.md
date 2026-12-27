# qdash-qibocal-emulator

`qdash-qibocal-emulator` is an optional QDash plugin that runs calibration tasks as
[Qibocal](https://github.com/qiboteam/qibocal) protocols on a
[Qibolab](https://github.com/qiboteam/qibolab) platform, by default a built-in physics
emulator. It adds the `qibocal_emulator` backend and four tasks that take a new qubit from no
stored calibration to a T1 measurement. It is a standalone package: QDash itself does not depend on `qibo`, `qibolab`, or
`qibocal`, and this package is not part of the QDash `uv` workspace or `uv.lock`. It is written
against [`qdash-plugin-sdk`](../../sdks/plugin-python/README.md) and imports nothing else from
QDash.

| Task | Qibocal protocol | Reads | Writes |
| --- | --- | --- | --- |
| `CheckResonatorSpectroscopy` | `resonator_spectroscopy` | nothing | `readout_frequency` (GHz) |
| `CheckQubitSpectroscopy` | `qubit_spectroscopy` | `readout_frequency` | `qubit_frequency` (GHz) |
| `CheckRabi` | `rabi_amplitude_signal` | `qubit_frequency`, `readout_frequency` | `pi_amplitude` (a.u.), `pi_duration` (ns) |
| `CheckT1` | `t1_signal` | the four values above | `t1` (μs) |

Values are stored in the QDash canonical units of the Qubex tasks. The backend converts them to
Qibolab units (Hz, ns) only when it applies them to the platform, in
`qdash_qibocal_emulator/units.py`.

## Try it with Docker Compose

[`deploy/compose.yaml`](deploy/compose.yaml) in this directory adds this backend to the prebuilt
QDash stack as the default, with an API image that lists its template
(`qdash-qibocal-emulator-api`) and a `qibocal-worker` service on the published
`qdash-qibocal-emulator-worker` image. It is a single file that needs no checkout and builds
nothing. Download it next to the stack's `compose.yaml` and `.env`, prepared as [the deploy
guide](../../deploy/README.md#try-an-emulator-plugin-backend) describes (`QDASH_VERSION=beta`),
and start the stack with it:

```bash
curl -fsSLO https://raw.githubusercontent.com/oqtopus-team/qdash/develop/deploy/compose.qibocal-emulator.yaml
docker compose -f compose.yaml -f compose.qibocal-emulator.yaml up -d
```

The downloaded file is an identical copy of this directory's overlay. In a checkout, run the
overlay from the repository root instead, over the root `compose.yaml`:

```bash
docker compose -f compose.yaml -f plugins/qdash-qibocal-emulator/deploy/compose.yaml up -d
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
  -f plugins/qdash-qibocal-emulator/Dockerfile.api \
  -t ghcr.io/oqtopus-team/qdash-qibocal-emulator-api:beta plugins/qdash-qibocal-emulator
docker build --build-arg QDASH_WORKER_BASE=ghcr.io/oqtopus-team/qdash-worker-base-py312:beta \
  -t ghcr.io/oqtopus-team/qdash-qibocal-emulator-worker:beta plugins/qdash-qibocal-emulator
```

`Dockerfile.api` adds the package without its `worker` extra to `qdash-api` (set
`QDASH_API_IMAGE` to build on another API image); [Build the worker image](#build-the-worker-image)
describes the worker.

## Install

The package has two parts with different dependencies:

| Environment | Installs | What works |
| --- | --- | --- |
| QDash API, or a worker that does not run these tasks (Python 3.11 to 3.13) | `qdash-qibocal-emulator` (no extra) | Plugin discovery, the task catalog, the flow template, and `plugins.yaml` wiring |
| QDash workflow worker for this backend | `qdash-qibocal-emulator[worker]` | Everything above, plus the tasks on Qibocal |

The base package needs only `numpy` and `qdash-plugin-sdk`. In the API environment:

```bash
uv pip install -e sdks/plugin-python -e plugins/qdash-qibocal-emulator
```

In the environment of the QDash workflow worker that runs the tasks, add the `worker` extra,
which brings qibo, qibolab, qibocal, and kaleido. It was tested with qibocal 0.2.7,
qibolab 0.2.18, and qibo 0.3.7.

```bash
uv pip install -e sdks/plugin-python -e 'plugins/qdash-qibocal-emulator[worker]'
```

In the QDash development environment, `uv sync` already installs `qdash-plugin-sdk` as a workspace
member. Connecting the backend without the extra raises an `ImportError` that names it.

The extra includes `kaleido>=1.0.0`: qibocal 0.2.7 brings `plotly` 7, whose static image
export (`fig.write_image`, used when QDash saves a task's figure as PNG) needs kaleido 1, which in
turn drives a local Chrome or Chromium. Without a browser, PNG export fails and QDash saves only
the figure's JSON; install one with `kaleido_get_chrome` or your system package manager to get
PNG files.

qibocal 0.2.7 requires `plotly>=7`, and the QDash lock pins `plotly` 5, so installing the extra
upgrades `plotly` in that environment, and the next `uv sync` removes the plugin again. qibocal
0.2.6, the last release that accepts `plotly` 5, fails to import with qibo 0.3.7. To keep the
QDash development environment untouched, run the worker for this backend from a separate virtual
environment.

Installing the package registers both halves of the plugin through the `qdash.plugins` entry
point `qibocal_emulator = "qdash_qibocal_emulator.plugin:PLUGIN"`, so no `adapter` or
`task_modules` entry is needed. `qdash_qibocal_emulator.plugin` imports only the plugin SDK and
`qdash_qibocal_emulator.manifest`, and its `PluginSpec` contributes one backend:

| `BackendSpec` field | Value | Registers |
| --- | --- | --- |
| `adapter` | `qdash_qibocal_emulator.backend:QibocalEmulatorBackend` | The `qibocal_emulator` backend |
| `manifest` | `qdash_qibocal_emulator.manifest:MANIFEST` | The backend's API-side behavior and its flow template |
| `task_modules` | `qdash_qibocal_emulator.tasks` | The four tasks |

The worker imports neither the adapter nor the tasks until a run selects the `qibocal_emulator`
backend. The API lists the tasks by parsing their source; it needs the package on its import
path but not Qibocal.

The manifest declares no capabilities, so the backend stays database-only: chips and their
calibration live in the QDash database, with no configuration tree, parameter YAML write-back,
or wiring file. It only labels the backend `Qibocal emulator`, names the package as a source the
Agent may read, and points `flow_templates_dir_resolver` at `qdash_qibocal_emulator/templates/`.

## Build the worker image

The `Dockerfile` in this directory builds a QDash worker for the backend from this directory
alone. It starts from `ghcr.io/oqtopus-team/qdash-worker-base-py312:latest` (QDash's worker
base on Python 3.12), installs the package with its `worker` extra into the image's virtual
environment, and sets `QDASH_WORKER_ROLE=backend` and `QDASH_WORK_POOL=qibocal-pool`. The base
installs no `plotly`, so qibocal's `plotly` 7 conflicts with nothing there. The image has no
browser for kaleido, so it saves figures as JSON only. To build on a local base from a QDash
checkout:

```bash
docker build --target worker-base --build-arg PYTHON_VERSION=3.12 \
  -t qdash-worker-base:local-py312 .
docker build --build-arg QDASH_WORKER_BASE=qdash-worker-base:local-py312 \
  -t qdash-qibocal-emulator:local plugins/qdash-qibocal-emulator
docker run --rm qdash-qibocal-emulator:local \
  python -c "import qdash_qibocal_emulator, qibocal, qibolab; print('ok')"
```

Set `work_pool: qibocal-pool` on the backend in `config/app/plugins.yaml`, and run the image
next to the main worker as the
[deployment guide](https://oqtopus-team.github.io/qdash/developer-guide/workflow/plugins/deployment-and-diagnostics/)
describes.

## Configure the backend

Declare the backend in `config/app/plugins.yaml` for both the API and the worker, with its
options and the tasks to enable:

```yaml
default_backend: qibocal_emulator  # optional; selects it when a run names no backend
backends:
  qibocal_emulator:
    description: "Qibocal on a Qibolab emulator"
    options:
      platform: emulator      # Qibolab platform name; "dummy" is built in
      runcard: /opt/qibolab-platforms
      nshots: 1024
      relaxation_time: 100000 # ns between shots; omit to keep the platform's
    tasks:
      One Qubit:
        - CheckResonatorSpectroscopy
        - CheckQubitSpectroscopy
        - CheckRabi
        - CheckT1
```

An explicit `adapter` under `qibocal_emulator` replaces the installed plugin's adapter, for
example to point the name at a subclass of `QibocalEmulatorBackend`. Without the package installed, set
`adapter: "qdash_qibocal_emulator.backend:QibocalEmulatorBackend"` and list `qdash_qibocal_emulator.tasks` under
`task_modules` to load the plugin from `PYTHONPATH` instead.

QDash passes the backend's `options` to it as `backend_options` in the session config, with a
run's `ExecutionConfig.backend_options` overriding them key by key; the backend reads only that
merged mapping. The supported keys are:

| Key | Default | Meaning |
| --- | --- | --- |
| `platform` | `emulator` | Qibolab platform name. |
| `runcard` | unset | Directory of Qibolab platform folders, searched before `$QIBOLAB_PLATFORMS`. |
| `nshots` | `1024` | Shots of a protocol when the task does not set `shots`. |
| `relaxation_time` | platform's | Wait between shots, in ns. |
| `qubit_map` | numeric qids as ints | QDash qid to Qibolab qubit name, such as `{"0": "q0"}`. |

Qibolab finds a platform other than `dummy` in a folder under `runcard` or `$QIBOLAB_PLATFORMS`
that holds its `platform.py` and `parameters.json`. The backend resolves the platform in this
order:

1. A platform folder named `platform` under `runcard`, then under `$QIBOLAB_PLATFORMS`. A folder
   named `emulator` there replaces the built-in emulator, so real hardware or your own emulator
   can keep the default name.
2. Qibolab's built-in `dummy` platform, when `platform` is `dummy`. It returns random data, which
   is enough to check the wiring but not the fitted values.
3. The built-in emulator, only when `platform` is the default `emulator` and step 1 found
   no folder of that name. Any other name that Qibolab cannot find raises an error instead
   of falling back, and so does an error raised while loading a platform folder that exists,
   so a broken `emulator` folder never silently turns into simulated data.

### Built-in emulator

`qdash_qibocal_emulator/backend/emulator.py` is a Qibolab platform named `emulator` with qubits
`0` to `15`,
driven by a NumPy controller instead of hardware or QuTiP. It simulates each qubit as a
transmon read out through a dispersively coupled notch resonator, from the pulse sequences,
channel configurations, and sweepers that Qibocal sends, so the four tasks fit clean curves
and recover its hidden parameters. The physics lives in
`qdash_qibocal_emulator/backend/emulator_model.py`.

| Hidden parameter | Value for qubit `q` |
| --- | --- |
| Resonator frequency | 7 GHz + 25 MHz × q, ± 3 MHz |
| Resonator linewidth | 1.8 to 2.2 MHz |
| Qubit frequency | 5 GHz + 40 MHz × q, ± 10 MHz |
| π amplitude of the 40 ns Gaussian `RX` | 0.22 to 0.28 |
| T1 | 35 to 55 μs |

The platform starts with its probe 3 to 6 MHz and its drive 4 to 8 MHz away from the true
frequencies, inside the default sweeps of the spectroscopy tasks. The values come from a fixed
seed, and the shot noise is seeded from the qubit and the swept values, so a repeated run
returns the same data. `qdash_qibocal_emulator.backend.emulator.emulator_truths()` returns the hidden values.
The emulator supports frequency sweeps on channels and amplitude and duration sweeps on pulses,
which the four protocols use; other sweeps and raw acquisition raise `NotImplementedError`.
It builds on Qibolab's internal `Controller` base class, so a Qibolab release may break it.

The backend is database-only: chips live in MongoDB with no `qubex-config` tree, wiring file, or
configuration repository sync. Each task resolves its inputs from the qubit's stored calibration,
applies them to the platform just before it runs, and runs with Qibocal's platform update
disabled, so only the values QDash stores change the platform. The backend reads the stored
calibration through `BaseBackend.get_qubit_calibration_data`, which QDash binds to the database
for each execution.

## Run a calibration

With a chip of the `qibocal_emulator` backend in the database, the Workflow Editor offers the
**Qibocal Emulator Calibration** template (`qibocal_emulator_calibration`, category `testing`).
The plugin ships it in `qdash_qibocal_emulator/templates/` with its `templates.json` index, and
the API lists it from `GET /api/flows/templates` for deployments on the `qibocal_emulator`
backend. It runs `CheckResonatorSpectroscopy`, `CheckQubitSpectroscopy`, `CheckRabi`, and
`CheckT1` in order on each qubit, scheduled by MUX like a hardware run. With neither `mux_ids` nor `qids`, it
calibrates `MUX_IDS = [0, 1, 2, 3]`, all 16 qubits of a 16-qubit, 4-MUX chip, which the
execution dialog shows as the default targets. The default `execution_mode` is
`parallel_by_mux`: the MUXes run in parallel and the qubits of one MUX run one after another.
`mux_ids` (with `exclude_qids`) selects MUXes and takes precedence over `qids`, which selects
qubits. Pass `tasks` to rerun a subset.

Any flow that selects the backend runs the same tasks, for example:

```python
from qdash.calibration import OneQubit, QubitTargets, TaskCall
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context


@calibration_flow(session_name="Qibocal Emulator Bring-up")
def qibocal_bringup(username: str, chip_id: str, project_id: str | None = None):
    context = resolve_calib_context(username, chip_id, project_id=project_id, backend="qibocal_emulator")
    session = CalibrationSession.from_context(context)
    return session.run(
        targets=QubitTargets(qids=["0"]),
        steps=[
            OneQubit(
                step_id="bringup",
                tasks=[
                    TaskCall(name="CheckResonatorSpectroscopy"),
                    TaskCall(name="CheckQubitSpectroscopy"),
                    TaskCall(name="CheckRabi"),
                    TaskCall(name="CheckT1"),
                ],
            )
        ],
    )
```

Each task's figure shows the measured signal and Qibocal's fitted curve. `CheckRabi` plots the
first principal component of the IQ data, the signal Qibocal fits, and falls back to the IQ
magnitude without a fit curve when the fit is missing.

Each task's sweep is a run parameter. The spectroscopy tasks sweep `frequency_width` around the
platform's current frequency unless `frequency_range` sets absolute `[start, stop, step]` values
in GHz.

## Develop

The tests replace the Qibocal session with an in-memory emulator double, so they run in the
QDash development environment without Qibocal. From the repository root:

```bash
mise exec -- uv run --no-sync pytest plugins/qdash-qibocal-emulator/tests -q
mise exec -- uv run --no-sync ruff check plugins
mise exec -- sh -c 'cd plugins/qdash-qibocal-emulator && uv run --project ../.. --no-sync ty check --python ../../.venv src tests'
```

The package has two subpackages. `qdash_qibocal_emulator/backend/` holds the QDash adapter
(`adapter.py`), the Qibocal session (`runtime.py`), the lock and signal guard that let
`runtime.py` build Qibolab platforms on the worker threads of a `parallel_by_mux` run
(`platform_guard.py`), the conversion of a Qibolab platform into
`WiringIR` (`wiring.py`), and the built-in emulator (`emulator.py` and `emulator_model.py`).
`qdash_qibocal_emulator/tasks/` holds the tasks, grouped in category packages named after the
Qubex task categories; the four tasks here are in `tasks/one_qubit_coarse/`. `tasks/registry.py`
imports each category package and lists its tasks in `ONE_QUBIT_COARSE_TASKS` and `ALL_TASKS`,
and `tasks/__init__.py`, the plugin's task module, imports the registry so that
loading the package registers every task. The tasks share their base class (`base.py`) and the
fit and parameter helpers only the tasks use (`fits.py` and `params.py`). Unit conversion both
sides share lives in `qdash_qibocal_emulator/units.py`. To add a task category, create its
package under `tasks/` and add it to `tasks/registry.py`. `qdash_qibocal_emulator/manifest.py`
holds the database-only manifest, and `qdash_qibocal_emulator/templates/` holds the Workflow
Editor template and its `templates.json` index.

`backend/runtime.py` and `backend/emulator.py` are the only modules that import `qibocal` or
`qibolab`, and `tests/test_backend.py` checks that every plugin module outside `templates/`
imports only `qdash.plugin_sdk` from QDash. The flow template is user flow source the worker
runs, so it imports the public flow authoring API (`qdash.calibration` and `qdash.workflow`)
instead, and no plugin module imports it. `tests/test_flow_template.py` checks the template's
tasks, backend, and default targets. `tests/test_real_qibocal.py` runs the four tasks against real Qibocal on
the built-in emulator and checks the fitted values against its hidden parameters; it is skipped
without Qibocal. Run it in a throwaway environment that adds Qibocal to QDash's dependencies,
with QDash's `plotly` pin dropped:

```bash
mise exec -- sh -c 'uv export --frozen --no-hashes --no-emit-project --all-packages \
  | grep -v -e "^plotly==" -e "^kaleido==" -e "^-e " > /tmp/qdash-reqs.txt'
PYTHONPATH=src:sdks/plugin-python/src:sdks/python/src:clients/python/src:plugins/qdash-qibocal-emulator/src \
  uv run --python 3.12 --no-project --with-requirements /tmp/qdash-reqs.txt \
  --with qibocal --with qibolab --with "kaleido>=1.0.0" --with pytest \
  pytest plugins/qdash-qibocal-emulator/tests -q
```
