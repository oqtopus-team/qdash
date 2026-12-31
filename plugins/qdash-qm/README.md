# qdash-qm

> [!WARNING]
> **Experimental.** The `qm` backend runtime and its seven one-qubit tasks have been
> smoke-tested on an OPX1000 cluster with qm-qua 1.6, QuAM 0.6, and quam-builder 0.10, and the
> offline tests cover them against fake QM and QuAM doubles. The plugin is still experimental:
> backend options, QUA program builders, and task interfaces may change without
> backward-compatibility guarantees.

This experimental QDash plugin adds a `qm` backend that runs calibration experiments as native
QUA programs on a Quantum Machines cluster described by
[QuAM](https://github.com/qua-platform/quam) state and wiring. Each task module defines its own
QUA program builder, and the task's `run()` hands the backend a `QuaProgramRequest` (the
builder, the QuAM qubit, the sweep axes). The backend runs every request the same way through
`QMBackend.run_qua_program()`: it claims the cluster, builds the program from the qubit's QuAM
channels, submits it through the QM job queue, enforces the timeouts, and returns the fetched
streams as a `QuaProgramResult`. The task then fits the averaged IQ data and writes the result
to QDash. There is no generic pulse-sequence layer: the programs use whatever pulses,
integration weights, and channel types the QuAM state defines.

The plugin imports only `qdash.plugin_sdk` from QDash and registers through the `qdash.plugins`
entry point (`qm = "qdash_qm.plugin:PLUGIN"`). Its manifest
(`qdash_qm.manifest:MANIFEST`) declares no capabilities, so the API treats the backend as
database-only: no configuration tree, parameter YAML write-back, or wiring file. The QuAM state
is read by the worker from the paths in the backend options. The manifest also ships the
`Quantum Machines Calibration` flow template (`templates/qm_calibration.py`), which the Workflow
Editor offers for the `qm` backend.

![qdash-qm architecture: the QDash API image installs only the base package and reads the task source; the worker image installs the worker extra and runs the seven QUA tasks through QMBackend, which holds a cluster lease, submits programs to the QOP server and OPX cluster, loads the QuAM state read-only, and stores fitted outputs, figures, and raw data in QDash](architecture.svg)

The package follows the layout of the other QDash backend plugins:

| Path | Contents |
| --- | --- |
| `backend/` | `adapter.py` (`QMBackend`), `config.py` (options, QuAM state loading, cluster target), `session.py` (cluster lease, session, program request and result), `runtime.py` (the QM SDK runner) |
| `analysis/` | `fitting.py` (NumPy-only fits), `plotting.py` (Plotly JSON figures) |
| `tasks/` | `base.py` (`QMTask`), `params.py`, `registry.py`, `qua_compat.py` (QUA statements shared across qm-qua releases), and the tasks with their QUA programs in `one_qubit_coarse/` and `measurement/` |
| `templates/` | The flow template and its `templates.json` entry |

## Python versions and environments

QDash supports Python `>=3.11,<3.14`, and so does this package. The base package depends on
NumPy, PyYAML, and the plugin SDK only, so the API can discover the backend and list its tasks
without the QM software. The `worker` extra adds `qm-qua>=1.2,<2` and `quam>=0.4,<1`.

A QuAM state built with [quam-builder](https://github.com/qua-platform/quam-builder)
(`FixedFrequencyQuam`, `FluxTunableQuam`) also needs `quam-builder` in the worker, because
its components are quam-builder classes. It is not part of the `worker` extra; install the
release the state was built with next to it (the sequences were exercised with quam-builder
0.10).

| Environment | Installs | What works |
| --- | --- | --- |
| QDash API, or a worker that does not run these tasks | QDash and `qdash-qm` (no extra) | Plugin discovery, the AST task catalog, `plugins.yaml` wiring, and the offline tests |
| QDash workflow worker next to a cluster | QDash and `qdash-qm[worker]` | Everything above, plus the tasks on a real cluster |

Install the package into the API environment, or any environment that does not run the tasks:

```bash
uv pip install -e plugins/qdash-qm
```

Install it with the extra into the worker environment that reaches the cluster:

```bash
uv pip install -e 'plugins/qdash-qm[worker]'
```

`uv pip install` changes the environment outside the lockfile, so a later `uv sync` removes the
package; reinstall it after each sync. Connecting the backend without the extra raises an
`ImportError` that names it.

## Container images

QDash publishes two images of this plugin under the same tags as the rest of the stack, for
`linux/amd64` and `linux/arm64`. The overlay [`deploy/compose.yaml`](deploy/compose.yaml) in this
directory runs them; an installation without a checkout downloads its identical copy
`compose.qm.yaml`, as
[the deploy guide](../../deploy/README.md#connect-a-quantum-machines-cluster) describes:

| Image | Dockerfile | Contents |
| --- | --- | --- |
| `qdash-qm-api` | `Dockerfile.api` | `qdash-api` plus the base package (no qm-qua or QuAM), so the API lists the tasks and the Workflow Editor offers the template |
| `qdash-qm-worker` | `Dockerfile` | `qdash-worker-base-py312` plus the `worker` extra, on the `qm-pool` work pool |

In a checkout, run the overlay from the repository root, over the root `compose.yaml`:

```bash
QM_HOST=qm-server.example QM_CLUSTER_NAME=my_cluster QM_STATE_DIR=./quam_state \
  docker compose -f compose.yaml -f plugins/qdash-qm/deploy/compose.yaml up -d
```

To run the rest of the stack from source, name `-f deploy/compose.build.yaml` before the overlay
and add `--build`; `api` and `qm-worker` still run the published images. Use one backend overlay
at a time. The overlay's inline `plugins.yaml` replaces `./config.d` as the configuration override
directory of `api` and the workers, so no file there takes effect on them while the overlay is in
use.

`QDASH_VERSION` tags the published images, such as `beta`, `latest`, or `1.13.0`. The wheels
that `deploy/compose.build.yaml` builds take their optional PEP 440 version, such as
`1.13.0+local`, from `QDASH_WHEEL_VERSION` instead.

Both images build from this directory alone. To run local changes, or to add quam-builder for a state
built with it, build them from the repository root under the names the overlay pulls:

```bash
docker build --build-arg QDASH_API_IMAGE=ghcr.io/oqtopus-team/qdash-api:beta \
  -f plugins/qdash-qm/Dockerfile.api \
  -t ghcr.io/oqtopus-team/qdash-qm-api:beta plugins/qdash-qm
docker build --build-arg QDASH_WORKER_BASE=ghcr.io/oqtopus-team/qdash-worker-base-py312:beta \
  --build-arg QUAM_BUILDER_SPEC="quam-builder @ git+https://github.com/qua-platform/quam-builder.git@<ref>" \
  -t ghcr.io/oqtopus-team/qdash-qm-worker:beta plugins/qdash-qm
```

Leave out `QUAM_BUILDER_SPEC` for a worker with qm-qua and QuAM only, as published.
quam-builder is not on PyPI, so set `<ref>` to the release or commit the QuAM state was built
with.

## Configure

The entry point registers the backend. Set its options, and group its tasks, in
`config/app/plugins.yaml`:

```yaml
backends:
  qm:
    description: "Quantum Machines cluster (experimental)"
    options:
      host: qm-server.lab.example
      cluster_name: lab_cluster
      quam_state: /data/quam_state        # state.json + wiring.json, as QuAM saves them
      lock_dir: /shared/qdash-qm-locks    # a directory every cluster user can reach
      lock_scope: execution
      lock_timeout_s: 900
      queue_timeout_s: 600
    tasks:
      One Qubit:
        - CheckResonatorSpectroscopy
        - CheckQubitSpectroscopy
        - CheckRabi
        - CheckT1
        - CheckRamsey
        - CheckT2Echo
      Measurement:
        - ReadoutClassification
```

QDash merges these `options` into each run's `backend_options`, and a run's own
`backend_options` override them key by key. Unknown keys and wrong types are rejected when the
backend is built.

| Option | Default | Meaning |
| --- | --- | --- |
| `host` | QuAM `network.host` | Address of the Quantum Machines Manager (QOP server). |
| `port` | QuAM `network.port`, else the QM SDK default | QOP server port. |
| `cluster_name` | QuAM `network.cluster_name`, else the default cluster | Cluster on the QOP server. |
| `quam_state` | required | A QuAM state directory (every `*.json` file in it is merged), a `.json`/`.yaml`/`.yml` file, or an inline mapping. |
| `quam_wiring` | none | An extra QuAM document (path or mapping) merged into the state, for a wiring file kept elsewhere. |
| `quam_root_class` | the state's `__class__` | `"module:Class"` of the QuAM root class to load the state with, such as `"quam_builder.architecture.superconducting.qpu:FixedFrequencyQuam"` or `"quam.components:QuamRoot"`. |
| `qubit_map` | see below | QDash qid to QuAM qubit name, such as `{"0": "qA1"}`. |
| `max_batch_qubits` | every QuAM qubit | The most qubits one QUA program measures simultaneously, at least 2. |
| `lock_scope` | `execution` | `execution` claims the cluster for each program; `session` from connect to disconnect. |
| `lock_dir` | none | Shared directory for the cross-process cluster lock file. |
| `lock_timeout_s` | `600` | Longest wait for the cluster lock. |
| `queue_timeout_s` | `600` | Longest wait for free controller ports and for the QM queue to start a program. |
| `result_timeout_s` | `600` | Longest wait for a running program's results. |
| `poll_interval_s` | `1` | Interval between lock and port retries. |

The state files are merged at the top level, as QuAM merges the files of a saved machine; a key
defined in two files, or twice in one mapping of a single JSON or YAML file, is an error rather
than a silent override.

A state saved from a project's own QuAM subclass records it under `__class__`, such as
`quam_config.my_quam.Quam`, which the worker usually cannot import. Set `quam_root_class` to
an importable root class that describes the same components; the backend then loads the state
with that class and hands QuAM a copy whose `__class__` names it. When the recorded class
cannot be imported and no `quam_root_class` is set, connecting fails with an error that says
so. Only the root class is replaced: components that record a class of their own must still be
importable.

`QuamRoot.load` reads a file through QuAM's `JSONSerialiser`, which turns integer-string keys
back into `int`, but it skips that step when given a mapping. The backend passes the merged
state as a mapping, so it converts those keys itself first (`convert_int_keys` in
`backend/runtime.py`); integer-keyed mappings such as an MW-FEM port's `upconverters` then load
as `{1: ...}`, as they would from the file. The state the backend keeps is not changed.

An unmapped numeric qid `"N"`
becomes QuAM qubit `"qN"`, and a qid that is already a QuAM qubit name passes through. Every
qubit a task runs on needs an `xy` and a `resonator` channel.

## Share a cluster with other users

A Quantum Machines cluster is usually shared by several people and programs, and the backend
is built to coexist with them:

- It opens its quantum machine with `close_other_machines=False`, so it never closes another
  user's machine. When the controller ports it needs are taken, opening fails, and it retries
  every `poll_interval_s` until `queue_timeout_s` runs out. A QUA configuration that fails
  validation (qm-qua's config and schema validation errors) is never mistaken for busy ports:
  it fails at once instead of being retried.
- It submits every program through the QM job queue, waits at most `queue_timeout_s` for it to
  start (cancelling it on timeout), and at most `result_timeout_s` for the results, cancelling
  the job if they do not arrive.
- It claims the cluster with a lease before running. The lease is named after the cluster the
  backend actually connects to: each of `host`, `port`, and `cluster_name` comes from the
  options when set, else from QuAM's `network` section, so a backend configured either way
  waits for the other. The lease always takes an in-process lock,
  so tasks in one worker never overlap on a cluster, and with `lock_dir` it also takes an
  exclusive `flock` on `qdash-qm-<cluster>-<sha256>.lock` in that directory, so QDash workers
  in other processes and on other hosts that share the directory wait too. The name is the
  plugin SDK's `ResourceLease` file name: the namespace and the cluster key with unsafe
  characters replaced by `_`, each cut to 64 characters, then the SHA-256 digest of the exact
  namespace and key together. The lock file records the holder's host, PID, and start time, and
  a claim that times out raises `ClusterBusyError` naming that holder. The operating system
  releases a `flock` when its process exits, so a crashed worker never leaves the cluster
  locked. Other tools can honor the same lock by taking an exclusive `flock` on the file;
  compute its path with `qdash_qm.backend.session.lock_file_path(lock_dir, cluster_key)` rather
  than rebuilding the name.
- With the default `execution` scope, the backend claims the cluster and opens its quantum
  machine only while a program runs, then closes the machine, so other users run between QDash
  tasks. With `session`, it holds the claim and the machine from connect to disconnect, for a
  calibration that must not be interleaved.

The backend reports these settings as a `SharedClusterCapability` from `get_capabilities()`, a
`SharedResourceCapability` subclass whose `resource_keys` holds the cluster key.
Programs submitted to one backend from several threads run one at a time, and disconnecting
waits for a running program instead of closing the connection under it.

## Tasks

| Task | Inputs (all optional) | QUA program | Run parameters | Output |
| --- | --- | --- | --- | --- |
| `CheckResonatorSpectroscopy` | none | Readout pulse swept in intermediate frequency around the resonator's configured frequency | `detuning_range` (Hz), `n_avg`, `relaxation_ns` | `readout_frequency` (GHz) |
| `CheckQubitSpectroscopy` | `readout_frequency` | Weak drive (`drive_operation`, `saturation` by default, scaled by `amplitude_scale`, 0.02 by default) swept in intermediate frequency around the xy channel's configured frequency, then readout | `detuning_range` (Hz, ±3 MHz by default), `drive_operation`, `amplitude_scale`, `n_avg`, `relaxation_ns` | `qubit_frequency` (GHz) |
| `CheckRabi` | `qubit_frequency`, `readout_frequency` | `pi_operation` (`x180`) with a swept `amplitude_scale`, then readout | `amplitude_range` (`np.linspace`, 0 to 1.99 by default), `pi_operation`, `n_avg`, `relaxation_ns` | `pi_scale`, `pi_amplitude`, `rabi_amplitude` (a.u.) |
| `CheckT1` | `readout_frequency` | `x180`, swept wait, readout | `delay_range` (ns), `n_avg`, `relaxation_ns` | `t1` (μs) |
| `CheckRamsey` | `qubit_frequency`, `readout_frequency` | `x90`, swept wait, frame rotation of `±detuning × t`, `x90`, readout | `delay_range` (ns), `detuning` (Hz), `n_avg`, `relaxation_ns` | `t2_star` (μs), `ramsey_frequency` (MHz), `qubit_frequency` (GHz) |
| `CheckT2Echo` | `qubit_frequency`, `readout_frequency` | `x90`, half the wait, `x180`, half the wait, `x90`, readout | `delay_range` (ns, the total wait), `n_avg`, `relaxation_ns` | `t2_echo` (μs) |
| `ReadoutClassification` | `qubit_frequency`, `readout_frequency` | Single shots: readout of the ground state, relaxation, `x180`, readout of the excited state | `n_shots`, `relaxation_ns` | `average_readout_fidelity`, `readout_fidelity_0`, `readout_fidelity_1`, `readout_snr` (a.u.) |

The tasks take their pulses from the QuAM state (the `x90`, `x180`, and drive operations of
the `xy` channel and the `readout` operation of the `resonator` channel). The averaging
programs average on the controller and save the averaged `I` and `Q` streams;
`ReadoutClassification` saves every shot with `save_all` as `I_g`, `Q_g`, `I_e`, and `Q_e`,
which the runtime fetches with `flat_struct=True`. Every shot ends with an `align` of the
qubit's `xy` and `resonator` channels, and only then the `relaxation_ns` wait on both, so the
next shot never starts under the readout. Result streams are declared with
`declare_output_stream` on qm-qua 1.6 and `declare_stream` on older releases.

The inputs are optional, so QDash records which stored values a measurement used.
`CheckResonatorSpectroscopy` reads nothing and runs on a qubit with no stored calibration.
A stored `readout_frequency` moves the resonator's intermediate frequency so the readout plays
there, and a stored `qubit_frequency` moves the xy channel's; the local oscillators stay where
QuAM put them, and a shift beyond the OPX's ±500 MHz is refused. Without them, QuAM's
frequencies are used. The output names, units, and descriptions match the Qubex tasks, so
results from either backend land on the same metrics; `pi_scale` and `readout_snr` have no
Qubex counterpart. The backend never writes back to QuAM, so a fitted `pi_scale` is stored
but the `x180` the later tasks play is still the QuAM pulse.

Run parameters are checked in `prepare_run()`, before the cluster is claimed: waits must be
multiples of 4 ns of at least 16 ns (each half of an echo wait too, so echo waits are
multiples of 8 ns of at least 32 ns), sweeps strictly increasing with at least two points,
counts positive integers, and amplitude scales within QUA's `[-2, 2 - 2^-16]` with steps no
finer than `2^-16`. The program builders also refuse a drive whose QuAM `amplitude` times its
largest scale would reach the DAC full scale of 1.0, and a Ramsey detuning above the Nyquist
frequency of the delay step.

`CheckRamsey` runs the delay sweep twice, with the virtual detuning added and then
subtracted. Its frame rotation is wrapped to `[-0.5, 0.5)` turns and the frame is reset before
every shot. The fringes oscillate at `|detuning − offset|` and `|detuning + offset|`, where
`offset` is the qubit frequency minus the drive frequency, so while the qubit is within the
detuning of the drive, `offset = (f₋ − f₊) / 2` gives the offset with its sign, which one
fringe cannot. The result is rejected when the fringes do not average to the detuning (within
5 %), as when the qubit is further away and they average to `|offset|`, or when the slower
fringe is at or below 5 % of the detuning, as when the qubit is just past it. Together the two
rule out every offset at or beyond the detuning; run again with a larger detuning. `ramsey_frequency` is the fringe with the
detuning added, and `t2_star` the mean of both fringes' decay times.

The `Quantum Machines Calibration` template runs the seven tasks in the order of the table
above (resonator, qubit, Rabi, T1, Ramsey, echo, readout) on MUX 0, one qubit at a time
(`execution_mode="sequential"`), because the backend runs one program at a time on the
cluster. `mux_ids` selects other MUXes, otherwise `qids` selects qubits.

Every averaged signal is the IQ projected onto its principal axis, except resonator
spectroscopy, which fits the IQ magnitude. The fits are NumPy only and report one-sigma
errors from the linearized covariance: a Lorentzian peak or dip for both spectroscopies,
`A·cos(2πfa + φ) + C` for Rabi (`pi_scale` is the first scale that reaches the extremum
opposite to the zero-amplitude signal), `A·exp(−t/T)·cos(2πft + φ) + C` for each Ramsey
fringe, and `A·exp(−t/T) + C` for T1 and the echo. `ReadoutClassification` places a linear
threshold along the line through the two state means at the point that maximizes
`(p(0|0) + p(1|1)) / 2`, and reports the SNR as the distance between the projected means
over their pooled standard deviation.

## Data integrity

Each task hands QDash the averaged complex IQ and its sweep axes as a `PreFitRawData` NetCDF
artifact from `extract_raw_data()`, which QDash saves before `postprocess()` runs, so the
measurement is kept even if the analysis or the figure fails. The artifact's `source_type` is
the program name (such as `qm.qua.t1` or `qm.qua.ramsey`); both spectroscopies save the
detuning and the absolute frequency, and Ramsey saves the delay with the sign of the detuning
of each point. `ReadoutClassification` saves every shot as complex IQ of shape
`(2, n_shots)`, one row per prepared state.

A task rejects its result with `validation_error`, and stores no output, when the data contain
NaN or infinite values or have no variation, when the fit's R² is at or below the task's
`r2_threshold` (0.7), when a fitted value is not finite or not positive, when the fit ended
at the edge of its search range (a decay much longer than the sweep, or a resonance outside
it), when the Rabi pi rotation lies beyond the swept scales, or when the Ramsey fringes do not
bracket the detuning. Readout shots are rejected when they are not finite or the two states'
means coincide; a readout that separates the states poorly is still stored, as a low
fidelity. Values are never coerced: a non-finite value is a rejection, not a zero. The figure, a
Plotly JSON `FigureArtifact` that needs neither Plotly nor an image renderer, is still saved.

## Known limitations

- Hardware coverage is a smoke test on one OPX1000 cluster with qm-qua 1.6, QuAM 0.6, and
  quam-builder 0.10; other controllers, front-end modules, and releases in the supported
  ranges are covered only by the offline tests, which use an offline runner and stand-ins for
  the QM SDK.
- The sign of the Ramsey `qubit_frequency` follows the convention that a positive frame
  rotation acts as a higher drive frequency. It was verified on an OPX1000 by shifting the
  drive frequency on purpose and checking that the recovered offset followed it.
- `relaxation_ns` defaults to 500 μs and does not read QuAM's `thermalization_time`.
- The runtime targets the QM job queue of qm-qua 1.2 and later (`add_to_queue` and
  `wait_until`) and falls back to the older `queue.add` and `wait_for_execution`.
- `CheckT1`, `CheckT2Echo`, and `CheckRabi` measure a step's qubits in one simultaneous QUA
  program over a shared sweep, unless the step sets `batch: false`; a qubit with its own run
  parameters gets a program of its own. The other tasks run one qubit at a time. Simultaneous
  programs are covered only by the offline tests.
- `lock_dir` needs POSIX file locks, so the cross-process lock is unavailable on Windows.

## Develop

The tests replace the QM runtime with an offline runner, so they run in the default QDash
development environment without qm-qua or QuAM. From the repository root:

```bash
mise exec -- env PYTHONPATH=plugins/qdash-qm/src \
  uv run --no-sync pytest plugins/qdash-qm/tests -q
mise exec -- uv run --no-sync ruff check plugins/qdash-qm
mise exec -- sh -c 'cd plugins/qdash-qm && uv run --project ../.. --no-sync ty check src tests'
```

`backend/runtime.py` imports `qm` and `quam` only inside `open_qm_runner`, and the program
builders in `tasks/one_qubit_coarse/` and `tasks/measurement/` and the helpers in
`tasks/qua_compat.py` import `qm.qua` only when called, so every plugin module imports without
the `worker` extra. `tests/test_programs.py` runs the builders against
a recording stand-in for `qm.qua`. `tests/test_backend.py` checks that every plugin module
except the flow template imports only `qdash.plugin_sdk` from QDash, that the template imports
only the flow authoring API (`qdash.calibration`, `qdash.workflow`), and that no other module
imports the QM software.
