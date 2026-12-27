# qdash-laboneq

> [!WARNING]
> **Experimental.** The `laboneq` backend has been run end to end only in LabOne Q's emulation
> mode, with laboneq and laboneq-applications 26.10.1, and the offline tests cover it against
> a fake LabOne Q API. It has **not** been run on Zurich Instruments hardware yet. Backend
> options, task interfaces, and the export layout may change without backward-compatibility
> guarantees, and the plugin stays out of the QDash documentation until it is validated on
> hardware.

This experimental QDash plugin adds a `laboneq` backend that runs calibration experiments as
native [LabOne Q](https://docs.zhinst.com/labone_q_user_manual/) experiments on Zurich
Instruments hardware. It loads the lab's own LabOne Q files, a device setup descriptor (YAML)
and a QPU serialized with `laboneq.serializers.save` (JSON), and every task hands the backend an
`ExperimentRequest`: a laboneq-applications tune-up experiment (`resonator_spectroscopy`,
`qubit_spectroscopy`, `amplitude_rabi`, `lifetime_measurement`, `ramsey`), the quantum element,
the sweep, and any calibrated values to use for this experiment only. The backend builds the
experiment with laboneq-applications, compiles and runs it through one `laboneq.simple.Session`,
and returns the acquired results with their native shapes and calibration traces. The task fits
them and writes the result to QDash.

The plugin imports only `qdash.plugin_sdk` from QDash and registers through the `qdash.plugins`
entry point (`laboneq = "qdash_laboneq.plugin:PLUGIN"`). It imports `laboneq` lazily, only when a backend
connects (`backend/runtime.py`) or verifies an export (`backend/export.py`), so the API, the task catalog, and the offline
tests work without it. The manifest (`qdash_laboneq.manifest:MANIFEST`) declares no API
capabilities: there is no configuration tree, parameter YAML, or wiring file in the UI. It ships
the `LabOne Q Calibration` flow template (`templates/laboneq_calibration.py`), which the
Workflow Editor offers for the `laboneq` backend.

| Path | Contents |
| --- | --- |
| `backend/` | `adapter.py` (`LabOneQBackend`), `config.py` (options), `descriptor.py` and `qpu.py` (readers of the native files), `preflight.py`, `mapping.py` (QDash to native parameters and units), `session.py` (setup lock, session lifecycle, timeouts), `runtime.py` (the LabOne Q runner), `replay.py` (emulation data), `export.py` (versioned QPU export) |
| `analysis/` | `fitting.py` (NumPy-only fits), `plotting.py` (Plotly JSON figures), `signal.py` (IQ to population) |
| `tasks/` | `base.py` (`LabOneQTask`), `params.py`, `registry.py`, and the five tasks in `one_qubit_coarse/` |
| `templates/` | The flow template and its `templates.json` entry |
| `examples/` | `emulation/` (a runnable demo) and `hardware/` (templates with per-lab placeholders) |

## Python versions and environments

QDash supports Python `>=3.11,<3.14`, and so does this package. The base package depends on
NumPy, PyYAML, and the plugin SDK only. The `worker` extra adds `laboneq>=26.10,<27` and
`laboneq-applications>=26.10,<27`; only 26.10.1 has been exercised.

| Environment | Installs | What works |
| --- | --- | --- |
| QDash API, or a worker that does not run these tasks | QDash and `qdash-laboneq` (no extra) | Plugin discovery, the AST task catalog, `plugins.yaml` wiring, and the offline tests |
| QDash workflow worker for the setup | QDash and `qdash-laboneq[worker]` | Everything above, plus the tasks in emulation and on hardware |

This package is not a member of the QDash uv workspace, and LabOne Q is never installed into
the root environment or `uv.lock`. Install it into the API environment, or any environment that
does not run the tasks:

```bash
uv pip install -e plugins/qdash-laboneq
```

Install it with the extra into the worker environment. One of laboneq-applications' transitive
dependencies still builds with `pkg_resources`, which setuptools 75 removed, so pin the build
environment below it:

```bash
echo 'setuptools<75' > /tmp/laboneq-build-constraints.txt
uv pip install --build-constraints /tmp/laboneq-build-constraints.txt \
  -e 'plugins/qdash-laboneq[worker]'
```

`uv pip install` changes the environment outside the lockfile, so a later `uv sync` removes the
package; reinstall it after each sync. Connecting the backend without the extra raises an
`ImportError` that names it.

## Container images

The images are not published; build them from this directory:

| Image | Dockerfile | Contents |
| --- | --- | --- |
| `qdash-laboneq-api` | `Dockerfile.api` | `qdash-api` plus the base package (no laboneq), so the API lists the tasks and the Workflow Editor offers the template |
| `qdash-laboneq-worker` | `Dockerfile` | `qdash-worker-base-py312` plus the `worker` extra and `examples/` (under `/opt/qdash-laboneq/examples`), on the `laboneq-pool` work pool |

```bash
docker build --build-arg QDASH_API_IMAGE=ghcr.io/oqtopus-team/qdash-api:latest \
  -f plugins/qdash-laboneq/Dockerfile.api -t qdash-laboneq-api plugins/qdash-laboneq
docker build --build-arg QDASH_WORKER_BASE=ghcr.io/oqtopus-team/qdash-worker-base-py312:latest \
  -t qdash-laboneq-worker plugins/qdash-laboneq
```

[`deploy/compose.yaml`](deploy/compose.yaml) in this directory is an overlay for the
repository-root `compose.yaml` that builds both images, makes `laboneq` the default backend, and
adds a `laboneq-worker` service. Run it from the repository root, after creating `.env` there from
`.env.example`. Without further settings it runs the emulation demo:

```bash
docker compose -f compose.yaml -f plugins/qdash-laboneq/deploy/compose.yaml up -d --build
```

The plugin images build on the published `qdash-api` and worker base images. To run the rest of
the stack from source, name `-f deploy/compose.build.yaml` before the overlay. Use one backend
overlay at a time.

`QDASH_VERSION` tags the published base images, such as `beta`, `latest`, or `1.13.0`. The wheels
that `deploy/compose.build.yaml` builds take their optional PEP 440 version, such as
`1.13.0+local`, from `QDASH_WHEEL_VERSION` instead.

For a lab setup, point the overlay at your files (paths relative to the repository root, or
absolute):

| Variable | Default | Meaning |
| --- | --- | --- |
| `LABONEQ_PLUGINS` | `./plugins/qdash-laboneq/examples/emulation/plugins.yaml` | The backend's options, merged over the deployment's `app/plugins.yaml` |
| `LABONEQ_CONFIG_DIR` | `./plugins/qdash-laboneq/examples/hardware` | Mounted read-only at `/laboneq_config`: `device_setup.yaml` and `qpu.json` |
| `LABONEQ_LOCK_DIR` | a named volume | Mounted at `/laboneq_locks`; a directory shared with other users of the instruments |

Exports are kept in the `laboneq-exports` volume, mounted at `/laboneq_exports`.

The deployment's configuration overrides (`QDASH_CONFIG_OVERRIDE_DIR`, `./config.d` by
default) stay in effect. QDash reads a single override directory, so before the other services
start a one-shot `laboneq-config` service (`python -m qdash_laboneq.compose_config`) copies
that tree into the `laboneq-config` volume and merges `LABONEQ_PLUGINS` over its
`app/plugins.yaml` there: mappings merge by key, a list or any other value from
`LABONEQ_PLUGINS` replaces the deployment's, and every other file, such as
`app/settings.yaml` or `agent/`, is copied as is. `api`, `user-flow-worker`, and
`laboneq-worker` read that copy. Run the `up` command again after changing either side. A
deployment that still has only the legacy `app/backend.yaml` is refused, as QDash refuses it.

## Configure

Set the backend's options, and group its tasks, in `config/app/plugins.yaml`. `examples/`
holds both variants: `emulation/plugins.yaml` runs as is in the worker image, and
`hardware/plugins.yaml` has a `<...>` placeholder for every per-lab value.

```yaml
backends:
  laboneq:
    description: "Zurich Instruments LabOne Q (experimental)"
    work_pool: "laboneq-pool"
    options:
      mode: hardware
      server_host: dataserver.lab.example
      server_port: 8004
      setup_name: qdash_laboneq_lab
      device_setup: /laboneq_config/device_setup.yaml
      qpu: /laboneq_config/qpu.json
      lock_dir: /laboneq_locks
      export_dir: /laboneq_exports
    tasks:
      One Qubit:
        - CheckResonatorSpectroscopy
        - CheckQubitSpectroscopy
        - CheckRabi
        - CheckT1
        - CheckRamsey
```

QDash merges these `options` into each run's `backend_options`, and a run's own
`backend_options` override them key by key. Unknown keys, wrong types, and options of the other
mode are rejected when the backend is built.

| Option | Default | Meaning |
| --- | --- | --- |
| `mode` | required | `hardware` or `emulation`; never inferred, see [Modes](#modes). |
| `device_setup` | required | The LabOne Q device setup descriptor: a `.yaml` path or an inline mapping. |
| `qpu` | required | The QPU saved with `laboneq.serializers.save`: a `.json` path or an inline mapping. |
| `server_host` | required in `hardware` | Host of the LabOne Data Server the instruments are registered with. |
| `server_port` | `8004` | Data Server port. |
| `setup_name` | `qdash_laboneq` | Name of the device setup in LabOne Q; in hardware mode it does not affect the setup lock. |
| `qubit_map` | see below | QDash qid to quantum element UID, such as `{"0": "q0"}`. |
| `replay_dir` | none | `emulation` only: recorded acquisitions to analyze, see [Replay recordings](#replay-recordings). |
| `replay_seed` | `0` | `emulation` only: seed of the synthetic response's noise. |
| `export_dir` | none | Where accepted parameters are exported, see [Export accepted calibration](#export-accepted-calibration). Without it nothing is written back. |
| `lock_scope` | `execution` | `execution` claims the setup for each experiment; `session` from connect to disconnect. |
| `lock_dir` | none | Shared directory for the cross-process setup lock file. |
| `lock_timeout_s` | `600` | Longest wait for the setup lock. |
| `connect_timeout_s` | `120` | Longest wait for `Session.connect`. |
| `run_timeout_s` | `900` | Longest wait for one experiment to compile and run. |
| `poll_interval_s` | `1` | Interval between lock retries. |

The descriptor and the QPU are parsed with duplicate keys refused, so a key written twice is an
error rather than a silent override. An unmapped numeric qid `"N"` becomes quantum element
`"qN"`, and a qid that already is a UID passes through. Each quantum element must be a
`laboneq_applications.qpu_types.tunable_transmon.TunableTransmonQubit`, and its `drive`,
`measure`, and `acquire` signals must be logical signals the descriptor wires to ports of the
right kind (IQ outputs for drive and measure, an acquire input for acquire).

### Preflight

The backend runs a preflight before it connects, and refuses to connect with a list of every
problem it found:

- the descriptor's instruments, connections, and logical signals; every quantum element's
  signals wired, with the right port kinds;
- every `qubit_map` target present in the QPU, and the QPU's elements of the supported class;
- in `hardware` mode, any `<...>`, `xxxx`, `changeme`, or `placeholder` left in the descriptor or
  `server_host`, any instrument address that is not a `DEVnnnn` serial, and a QPU exported from
  an emulation session (see [Export accepted calibration](#export-accepted-calibration));
- in either mode, a `replay_dir` that is not a directory, and an `export_dir` whose nearest
  existing ancestor is not a writable directory (preflight creates nothing).

Unit mapping between QDash outputs and the native `TunableTransmonQubit` parameters is fixed and
explicit; a value in an unexpected unit, or one that is not finite before or after the
conversion (such as `1e308` GHz in Hz), is refused rather than guessed:

| QDash parameter | Unit | Native parameter | Unit |
| --- | --- | --- | --- |
| `readout_frequency` | GHz | `readout_resonator_frequency` | Hz |
| `qubit_frequency` | GHz | `resonance_frequency_ge` | Hz |
| `pi_amplitude` | a.u. | `ge_drive_amplitude_pi` | a.u. |
| `hpi_amplitude` | a.u. | `ge_drive_amplitude_pi2` | a.u. |
| `t1` | μs | `ge_T1` | s |
| `t2_star` | μs | `ge_T2_star` | s |

## Modes

The mode is set explicitly in `backend_options.mode` and never falls back to the other one.
Both modes take the same native path: the same descriptor and QPU, the same
`DeviceSetup.from_descriptor`, the same laboneq-applications experiments, compiled and run
through the same `Session`.

- **`hardware`** connects with `Session.connect(do_emulation=False)` to the Data Server at
  `server_host:server_port` and reports the acquired data. `replay_dir` and `replay_seed` are
  refused, so a hardware run can never pick up replay data.
- **`emulation`** connects with `Session.connect(do_emulation=True)`. LabOne Q's emulator
  compiles and runs the experiment, which checks it against the device setup, but returns a
  constant placeholder for every acquisition. The backend keeps the native result handles,
  shapes, sweep axes, and calibration traces and substitutes deterministic data: a synthetic
  transmon modeled from the QPU baseline (resonances, Rabi rate, and coherence offset from the
  baseline by fixed amounts, with noise seeded from `replay_seed`, the qubit, and the
  experiment), or a recording from `replay_dir`. A replaced value of the wrong shape is an error.

Emulated results are tagged everywhere they appear: the raw-data `source_type` ends with
`.emulation_synthetic` or `.emulation_replay` instead of `.hardware`, figure titles say
`(emulated)` or `(replayed)`, every accepted result carries an `emulated_data` task warning,
and exports record the mode. The setup lock key of an emulated setup is
`emulation/<setup_name>`, so an emulation never blocks a hardware run.

### Replay recordings

`replay_dir` holds one JSON file per experiment and quantum element,
`<replay_dir>/<experiment>/<uid>.json`, in the `qdash-laboneq-replay/2` format that
`qdash_laboneq.backend.replay.write_recording` writes from an acquisition: the sweep, the
complex result, the calibration traces, and the acquisition settings (the experiment options,
the temporary parameters, and the quantum element's parameters with them applied). A missing
recording, a different sweep, different settings, a real or imaginary part that does not match
the sweep's shape, or missing calibration states is an error; it never falls back to the
synthetic model. Recordings in the `/1` format, which kept no settings, are refused; record
them again. To record a hardware run for later replay, call
`write_recording(run_result.raw_result, replay_dir, element)` on the `RunResult` of a task run
on hardware, with the quantum element of the run's QPU.

## Set up the hardware

The steps below prepare a lab for the first hardware run. They follow the Zurich Instruments
documentation; check the [LabOne Q installation guide](https://docs.zhinst.com/labone_q_user_manual/getting_started/installation/)
for the release you install.

1. **LabOne and firmware.** Install the LabOne release that matches the laboneq release in the
   worker image (26.10 for laboneq 26.10.x) on the Data Server host, then update every
   instrument's firmware from the LabOne UI to that release. laboneq refuses to run against a
   Data Server or firmware of another release.
2. **Data Server.** Run the LabOne Data Server on a host the instruments and the QDash worker
   both reach. It listens on TCP port 8004 by default; set `server_host` and `server_port` to
   it. Open that port between the worker and the Data Server, and keep the instruments and the
   Data Server on the same 1 GbE (or faster) network, without NAT between them.
3. **Instruments.** Connect each instrument to the Data Server in the LabOne UI, and cable the
   ZSync links from the PQSC (or QHUB) to every instrument; LabOne Q discovers them, so the
   descriptor lists no ZSync connections. Note each device serial (`DEVnnnnn`) and the options
   LabOne reports.
4. **Descriptor.** Copy `examples/hardware/device_setup.yaml` and replace the serials, options,
   and ports with your instruments and cabling. Keep the logical signal names (`q0/drive`,
   `q0/measure`, `q0/acquire`) in step with the quantum elements' signals in the QPU.
5. **QPU.** Build the quantum elements in LabOne Q, for example with
   `TunableTransmonQubit.from_device_setup`, set their parameters (local oscillators,
   resonance and readout frequencies, pulse amplitudes and lengths) from your existing
   calibration, and save the QPU with `laboneq.serializers.save(qpu, "qpu.json")`.
   `examples/hardware/qpu.json` shows the format. Drive local oscillators must be multiples of
   200 MHz on SHF instruments.
6. **Options.** Copy `examples/hardware/plugins.yaml`, replace `<DATA_SERVER_HOST>`, and set the
   paths, `lock_dir`, and `export_dir`.

### Smoke test

Run the smoke test on a setup the first time, after a LabOne or firmware update, and after
recabling. It starts with resonator spectroscopy, which reads out without driving the qubit:

1. Save the backend options of the setup (the `options` mapping of your `plugins.yaml`, with
   `mode: hardware`) as a YAML file, such as `/laboneq_config/smoke.yaml`.
2. In an environment with the `worker` extra and pytest (the worker, or the one in
   [Develop](#develop)), from `plugins/qdash-laboneq` in a checkout of the repository, run:

   ```bash
   QDASH_LABONEQ_HARDWARE_CONFIG=/laboneq_config/smoke.yaml PYTHONPATH=src:tests \
     python -m pytest tests/real_backend -k hardware_smoke -s
   ```

   The test runs preflight, connects, runs `CheckResonatorSpectroscopy` on qid `0`
   (`QDASH_LABONEQ_HARDWARE_QID` selects another), checks that the data are tagged as measured
   hardware data, prints the fitted outputs, and disconnects.
3. Check the printed readout frequency against the QPU baseline. Then add
   `QDASH_LABONEQ_HARDWARE_TASKS=all` to run the whole tune-up, which drives the qubit.
4. Run the `LabOne Q Calibration` flow from QDash on one qubit, and review the figures and raw
   data. Only then configure `export_dir` and review the first export before any other LabOne Q
   session loads it.

## Tasks

| Task | Inputs (all optional) | laboneq-applications experiment | Run parameters | Output |
| --- | --- | --- | --- | --- |
| `CheckResonatorSpectroscopy` | none | `resonator_spectroscopy` around `readout_resonator_frequency` | `detuning_range` (Hz, `np.arange`, ±5 MHz by 100 kHz), `count` | `readout_frequency` (GHz) |
| `CheckQubitSpectroscopy` | `readout_frequency` | `qubit_spectroscopy` around `resonance_frequency_ge` | `detuning_range` (Hz, ±5 MHz by 100 kHz), `count` | `qubit_frequency` (GHz) |
| `CheckRabi` | `qubit_frequency`, `readout_frequency` | `amplitude_rabi` | `amplitude_range` (a.u., `np.linspace`, 0 to 1 in 41 points), `count` | `pi_amplitude`, `hpi_amplitude`, `rabi_amplitude` (a.u.) |
| `CheckT1` | `qubit_frequency`, `readout_frequency`, `pi_amplitude` | `lifetime_measurement` | `delay_range` (ns, 0 to 120 μs in 61 points), `count` | `t1` (μs) |
| `CheckRamsey` | `qubit_frequency`, `readout_frequency`, `hpi_amplitude` | `ramsey` with a virtual detuning | `delay_range` (ns, 0 to 20 μs in 101 points), `detuning` (Hz, 1 MHz), `count` | `t2_star` (μs), `ramsey_frequency` (MHz), `qubit_frequency` (GHz) |

`count` is the number of averages, 1024 by default. Stored inputs set the matching native
parameters for that experiment only (on a copy of the quantum element); the QPU the backend
loaded is never changed. Without them, the QPU baseline is used. The output names, units, and
descriptions match the Qubex and qm tasks, so results from each backend land on the same
metrics.

The `LabOne Q Calibration` template runs the five tasks in the order of the table, one qubit at
a time (`execution_mode="sequential"`), because the backend runs one experiment at a time on a
setup. `mux_ids` selects MUXes, otherwise `qids` selects qubits. With neither, it calibrates
qubits `0` and `1`, the two quantum elements of the example QPU: a MUX of a chip without a
topology covers four qubits, and the tasks refuse a qubit the QPU does not define. For a lab's
own QPU, edit `QIDS` in the template or pass `mux_ids` or `qids`.

The spectroscopies fit a Lorentzian to the magnitude of the IQ signal (a dip for the
resonator). Rabi, T1, and Ramsey use the `g` and `e` calibration traces the experiments acquire
to convert the IQ signal to excited-state population; without them the IQ is projected onto its
principal axis. The fits are NumPy only and report one-sigma errors from the linearized
covariance: `A·cos(2πfa + φ) + C` for Rabi (the pi amplitude is the first amplitude that reaches
the extremum opposite to the zero-amplitude signal, and the pi/2 amplitude where the
oscillation has turned half as far), `A·exp(-t/T) + C` for T1, and `A·exp(-t/T)·cos(2πft + φ) + C` for Ramsey. Following
laboneq-applications, the Ramsey `qubit_frequency` is the drive frequency plus the detuning
minus the fitted fringe frequency. The fringe fit searches from a quarter period over the
delays up to the Nyquist frequency of the mean delay step, so a `detuning` outside that range
is refused before the experiment runs.

## Data integrity

Each task hands QDash the acquired complex result and its sweep axis as a `PreFitRawData`
artifact from `extract_raw_data()`, which QDash saves before `postprocess()` runs, so the
measurement is kept even if the analysis or the figure fails. Its `source_type` is
`laboneq.<experiment>.<origin>`, such as `laboneq.ramsey.hardware`; the calibration traces are
saved as a second artifact. The run result also keeps the native result handles and the
experiment options as provenance.

A task rejects its result with `validation_error`, and stores no output, when the data contain
NaN or infinite values or have no variation, when the fit's R² is at or below `r2_threshold`
(0.7), when a fitted value is not finite or not positive, when the fit ended at the edge of its
search range, when the resonator response is a peak rather than a dip, or when the Rabi pi
amplitude lies beyond the swept range. Values are never coerced: a non-finite value is a
rejection, not a zero. The figure, a Plotly JSON `FigureArtifact`, is still saved.

## Sessions and shared instruments

- The backend connects one `Session` per backend instance, with `connect_timeout_s`, and
  disconnects it on `disconnect()`. A native `connect()` that fails is disconnected before the
  error is reported.
- It claims the setup with a lease over several lock keys: the Data Server
  (`dataserver/<host>:<port>`, with the host lowercased and IP addresses in compressed form)
  and every instrument of the descriptor (`device/<serial>`, lowercased). `setup_name` is not
  part of any key, so two setups that share the Data Server or any one instrument wait for each
  other however they are named or spelled. An emulated setup's only key is
  `emulation/<setup_name>`, so emulation never blocks hardware. The lease takes the keys in
  sorted order and releases them in reverse, and a claim that fails part way releases what it
  took, so two leases never deadlock.
- For each key the lease always takes an in-process lock, so tasks in one worker never
  overlap, and with `lock_dir` it also takes an exclusive `flock` on
  `qdash-laboneq-<key>-<sha256>.lock` in that directory, so QDash workers in other processes
  and on other hosts that share the directory wait too. The name is the plugin SDK's
  `ResourceLease` file name: the namespace and the key with unsafe characters replaced by `_`,
  each cut to 64 characters, then the SHA-256 digest of the exact namespace and key together.
  The lock file records the holder's host, PID, and start time, and a claim that times out
  raises `SetupBusyError` naming that holder. Other tools can honor the same lock by taking an
  exclusive `flock` on the files; compute a file's path with
  `qdash_laboneq.backend.session.lock_file_path(lock_dir, key)` rather than rebuilding the name.
  Because the directory is shared, a lock file that is a symbolic link, not a regular file, or
  hard-linked is refused, never followed or truncated.
- Connecting, every experiment, and disconnecting run under the lease. With the default
  `execution` scope each of them claims the setup for itself, so a `disconnect()` waits for
  another owner instead of disconnecting under it, and raises `SetupBusyError` (leaving the
  backend connected) if the claim times out. With `session` the claim lasts from connect to
  disconnect.
- A connect or experiment that does not finish within its timeout returns `TimeoutError` at
  once, about `connect_timeout_s` or `run_timeout_s` after it started. The run is asked to
  abort, and its helper thread keeps the runner and the lease: it closes the runner and
  releases the lease only after the vendor call has returned, so the next owner never shares
  the setup with an abandoned call. The next task reconnects, replacing the closed session. A
  run that fails returns its error at once too: a helper thread closes the runner and only then
  releases the lease.

## Export accepted calibration

Measuring never changes the instruments or the QPU file the backend loaded. Applying calibration
is a separate, explicit step: only when `export_dir` is set does the backend offer a
`ParameterExportCapability`, and QDash then calls its parameter updater for the outputs of
results it accepted. The export uses LabOne Q's own serialization:

- `<export_dir>/qpu.json` is the current export, which a later session or another LabOne Q user
  loads with `laboneq.serializers.load`. It starts as a copy of the baseline QPU.
- `<export_dir>/versions/qpu-vNNNN.json` keeps every version, never overwritten.
- `<export_dir>/audit.jsonl` records each write, rollback, restore, and failed write: the
  version, the quantum element, each native parameter with its previous and new value, the mode,
  and the SHA-256 of the file before and after.
- `qpu.json.provenance.json`, and one sidecar per version, records the mode that produced the
  values. `qpu.json` and its sidecar are published as a pair: a write that fails part way puts
  the previous pair back (or removes both on the first export), removes the new version files,
  and records `write_failed` in the audit log.

Each write changes only the mapped native parameters of one quantum element, in native units,
and preserves every other field as read. Values are checked first (frequencies and times
positive and finite, amplitudes in `(0, 1]`). The file is written atomically, read back and
compared with the intended document, and loaded with `laboneq.serializers.from_dict` and
compared parameter by parameter; a write that fails verification is undone before the error
propagates. The first export is written even when the values equal the baseline, so `verify`
has a file to check; later writes that change nothing are skipped. Rollback restores the previous values of the fields a write changed, and reports a
conflict instead of overwriting a field that changed since.

To use an export, point `qpu` at `<export_dir>/qpu.json` (or a version file). Hardware
preflight refuses a QPU whose provenance says it was exported from an emulation session, so
emulated values never reach the instruments; a hand-written QPU without a sidecar is accepted.
An exporter never builds on a current export whose provenance is missing or names the other
mode: a hardware session refuses to export into an emulation export directory, which would
relabel its emulated values as measured, and the reverse. Give each mode its own
`export_dir`.

## Known limitations

- Not yet run on hardware. Emulation, which compiles every experiment against the example
  SHFQC and PQSC setup, and the offline tests against a fake LabOne Q API are the only coverage.
- Only laboneq and laboneq-applications 26.10.1 have been exercised; the extra allows 26.10.x.
- Only `TunableTransmonQubit` quantum elements and the five one-qubit experiments above are
  supported; flux, two-qubit, and readout-classification experiments are not.
- Tasks run one qubit at a time; batch execution is not supported.
- The images are not published, and the overlay builds them locally.
- `lock_dir` needs POSIX file locks, so the cross-process lock is unavailable on Windows.

## Develop

The offline tests replace the LabOne Q API with a fake, so they run in the default QDash
development environment without laboneq. From the repository root:

```bash
mise exec -- env PYTHONPATH=plugins/qdash-laboneq/src \
  uv run --no-sync pytest plugins/qdash-laboneq/tests -q
mise exec -- uv run --no-sync ruff check plugins/qdash-laboneq
mise exec -- sh -c 'cd plugins/qdash-laboneq && uv run --project ../.. --no-sync ty check src tests'
```

The tests under `tests/real_backend/` need the `worker` extra and are skipped without it. Run
them in an environment of their own, never the root one:

```bash
cd plugins/qdash-laboneq
uv venv /tmp/qdash-laboneq-venv --python 3.12
echo 'setuptools<75' > /tmp/laboneq-build-constraints.txt
VIRTUAL_ENV=/tmp/qdash-laboneq-venv uv pip install \
  --build-constraints /tmp/laboneq-build-constraints.txt \
  -e ../../sdks/plugin-python -e '.[worker]' pytest
PYTHONPATH=src:tests /tmp/qdash-laboneq-venv/bin/python -m pytest tests/real_backend -q
```

They run every task's experiment on real LabOne Q in emulation, round-trip an export through
`laboneq.serializers`, and skip the hardware smoke test unless `QDASH_LABONEQ_HARDWARE_CONFIG`
is set. `tests/test_isolation.py` checks that every plugin module except the flow template
imports only `qdash.plugin_sdk` from QDash, that the template imports only the flow authoring
API, and that only `backend/runtime.py` and the exporter's native loader import `laboneq`, and
only lazily.
