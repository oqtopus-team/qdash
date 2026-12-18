# qdash-qm

> [!WARNING]
> **Experimental.** `qdash-qm` has been verified only by offline tests against fake QM and QuAM
> doubles. It has not yet been validated against real Quantum Machines hardware or a live
> `qm-qua`/`quam` installation. Backend options, QUA program builders, and task interfaces may
> change without backward-compatibility guarantees.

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

The package follows the layout of the other QDash backend plugins:

| Path | Contents |
| --- | --- |
| `backend/` | `adapter.py` (`QMBackend`), `config.py` (options, QuAM state loading, cluster target), `session.py` (cluster lease, session, program request and result), `runtime.py` (the QM SDK runner) |
| `analysis/` | `fitting.py` (NumPy-only fits), `plotting.py` (Plotly JSON figures) |
| `tasks/` | `base.py` (`QMTask`), `params.py`, `registry.py`, and the tasks with their QUA programs in `one_qubit_coarse/` |
| `templates/` | The flow template and its `templates.json` entry |

## Python versions and environments

QDash supports Python `>=3.11,<3.14`, and so does this package. The base package depends on
NumPy, PyYAML, and the plugin SDK only, so the API can discover the backend and list its tasks
without the QM software. The `backend` extra adds `qm-qua>=1.2,<2` and `quam>=0.4,<0.5`.

| Environment | Installs | What works |
| --- | --- | --- |
| QDash API, or a worker that does not run these tasks | QDash and `qdash-qm` (no extra) | Plugin discovery, the AST task catalog, `plugins.yaml` wiring, and the offline tests |
| QDash workflow worker next to a cluster | QDash and `qdash-qm[backend]` | Everything above, plus the tasks on a real cluster |

Install the package into the API environment, or any environment that does not run the tasks:

```bash
uv pip install -e plugins/qdash-qm
```

Install it with the extra into the worker environment that reaches the cluster:

```bash
uv pip install -e 'plugins/qdash-qm[backend]'
```

`uv pip install` changes the environment outside the lockfile, so a later `uv sync` removes the
package; reinstall it after each sync. Connecting the backend without the extra raises an
`ImportError` that names it.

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
        - CheckT1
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
| `quam_root_class` | the state's `__class__` | `"module:Class"` of the QuAM root class to load the state with. |
| `qubit_map` | see below | QDash qid to QuAM qubit name, such as `{"0": "qA1"}`. |
| `lock_scope` | `execution` | `execution` claims the cluster for each program; `session` from connect to disconnect. |
| `lock_dir` | none | Shared directory for the cross-process cluster lock file. |
| `lock_timeout_s` | `600` | Longest wait for the cluster lock. |
| `queue_timeout_s` | `600` | Longest wait for free controller ports and for the QM queue to start a program. |
| `result_timeout_s` | `600` | Longest wait for a running program's results. |
| `poll_interval_s` | `1` | Interval between lock and port retries. |

The state files are merged at the top level, as QuAM merges the files of a saved machine; a key
defined in two files, or twice in one mapping of a single JSON or YAML file, is an error rather
than a silent override. An unmapped numeric qid `"N"`
becomes QuAM qubit `"qN"`, and a qid that is already a QuAM qubit name passes through. Every
qubit a task runs on needs an `xy` and a `resonator` channel.

## Share a cluster with other users

A Quantum Machines cluster is usually shared by several people and programs, and the backend
is built to coexist with them:

- It opens its quantum machine with `close_other_machines=False`, so it never closes another
  user's machine. When the controller ports it needs are taken, opening fails, and it retries
  every `poll_interval_s` until `queue_timeout_s` runs out.
- It submits every program through the QM job queue, waits at most `queue_timeout_s` for it to
  start (cancelling it on timeout), and at most `result_timeout_s` for the results, cancelling
  the job if they do not arrive.
- It claims the cluster with a lease before running. The lease is named after the cluster the
  backend actually connects to: each of `host`, `port`, and `cluster_name` comes from the
  options when set, else from QuAM's `network` section, so a backend configured either way
  waits for the other. The lease always takes an in-process lock,
  so tasks in one worker never overlap on a cluster, and with `lock_dir` it also takes an
  exclusive `flock` on `qdash-qm-<cluster>.lock` in that directory, so QDash workers in other
  processes and on other hosts that share the directory wait too. The lock file records the
  holder's host, PID, and start time, and a claim that times out raises `ClusterBusyError`
  naming that holder. The operating system releases a `flock` when its process exits, so a
  crashed worker never leaves the cluster locked. Other tools can honor the same lock by taking
  an exclusive `flock` on the file.
- With the default `execution` scope, the backend claims the cluster and opens its quantum
  machine only while a program runs, then closes the machine, so other users run between QDash
  tasks. With `session`, it holds the claim and the machine from connect to disconnect, for a
  calibration that must not be interleaved.

The backend reports these settings as a `SharedClusterCapability` from `get_capabilities()`.
Programs submitted to one backend from several threads run one at a time, and disconnecting
waits for a running program instead of closing the connection under it.

## Tasks

| Task | Inputs | QUA program | Run parameters | Output |
| --- | --- | --- | --- | --- |
| `CheckResonatorSpectroscopy` | none | Readout pulse swept in intermediate frequency around the resonator's configured frequency | `detuning_range` (Hz), `n_avg`, `relaxation_ns` | `readout_frequency` (GHz) |
| `CheckT1` | `readout_frequency` (GHz, optional) | `x180`, swept wait, readout | `delay_range` (ns), `n_avg`, `relaxation_ns` | `t1` (μs) |

Both programs average on the controller and save the averaged `I` and `Q` streams. The tasks
take their pulses from the QuAM state (the `x180` operation of the `xy` channel and the
`readout` operation of the `resonator` channel). `CheckResonatorSpectroscopy` reads nothing
from the QDash database, so it runs on a qubit with no stored calibration. `CheckT1` declares
`readout_frequency` as an optional input, so QDash records which stored value the measurement
used: when one is stored, the program first moves the resonator's intermediate frequency so the
readout plays at that frequency (the local oscillator stays where QuAM put it, and a shift
beyond the OPX's ±500 MHz is refused); when none is stored, it reads out at the QuAM frequency.
The output names, units, and descriptions match the Qubex tasks, so results from either backend
land on the same metrics.

Run parameters are checked in `prepare_run()`, before the cluster is claimed: waits must be
multiples of 4 ns of at least 16 ns, sweeps strictly increasing with at least two points, and
`n_avg` a positive integer.

The `Quantum Machines Calibration` template runs `CheckResonatorSpectroscopy` and then
`CheckT1` on MUX 0, one qubit at a time (`execution_mode="sequential"`), because the backend
runs one program at a time on the cluster. `mux_ids` selects other MUXes, otherwise `qids`
selects qubits.

`CheckT1` projects the IQ points onto their principal axis and fits
`A·exp(−t/T1) + C`; `CheckResonatorSpectroscopy` fits a Lorentzian to the IQ magnitude. Both
fits are NumPy only and report one-sigma errors from the linearized covariance.

## Data integrity

Each task hands QDash the averaged complex IQ and its sweep axes as a `PreFitRawData` NetCDF
artifact from `extract_raw_data()`, which QDash saves before `postprocess()` runs, so the
measurement is kept even if the analysis or the figure fails. The artifact's `source_type` is
the program name (`qm.qua.t1`, `qm.qua.resonator_spectroscopy`); resonator spectroscopy saves
both the detuning and the absolute readout frequency.

A task rejects its result with `validation_error`, and stores no output, when the data contain
NaN or infinite values or have no variation, when the fit's R² is at or below the task's
`r2_threshold` (0.7), when a fitted value is not finite or not positive, or when the fit ended
at the edge of its search range (a decay much longer than the sweep, or a resonance outside
it). Values are never coerced: a non-finite value is a rejection, not a zero. The figure, a
Plotly JSON `FigureArtifact` that needs neither Plotly nor an image renderer, is still saved.

## Known limitations

- The QUA programs and the QM runtime have not yet been run against a real cluster; the tests
  cover them with an offline runner and stand-ins for the QM SDK. The hardware smoke test is a
  later milestone of the plugin.
- The runtime targets the QM job queue of qm-qua 1.2 (`add_to_queue` and `wait_until`) and
  falls back to the older `queue.add` and `wait_for_execution`.
- Tasks run one qubit at a time; batch execution is not supported.
- `lock_dir` needs POSIX file locks, so the cross-process lock is unavailable on Windows.

## Develop

The tests replace the QM runtime with an offline runner, so they run in the default QDash
development environment without qm-qua or QuAM. From the repository root:

```bash
nix develop -c env PYTHONPATH=plugins/qdash-qm/src \
  uv run --no-sync pytest plugins/qdash-qm/tests -q
nix develop -c uv run --no-sync ruff check plugins/qdash-qm
nix develop -c sh -c 'cd plugins/qdash-qm && uv run --project ../.. --no-sync ty check src tests'
```

`backend/runtime.py` imports `qm` and `quam` only inside `open_qm_runner`, and the program
builders in `tasks/one_qubit_coarse/` import `qm.qua` only inside the builder, so every plugin
module imports without the `backend` extra. `tests/test_programs.py` runs the builders against
a recording stand-in for `qm.qua`. `tests/test_backend.py` checks that every plugin module
except the flow template imports only `qdash.plugin_sdk` from QDash, that the template imports
only the flow authoring API (`qdash.calibration`, `qdash.workflow`), and that no other module
imports the QM software.
