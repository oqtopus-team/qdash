# qdash-qibocal (experimental)

`qdash-qibocal` is an experimental QDash plugin that runs calibration tasks as
[Qibocal](https://github.com/qiboteam/qibocal) protocols on a
[Qibolab](https://github.com/qiboteam/qibolab) platform, by default an emulator. It adds the
`qibocal` backend and four tasks that take a new qubit from no stored calibration to a T1
measurement. It is a standalone package: QDash itself does not depend on `qibo`, `qibolab`, or
`qibocal`, and this package is not part of the QDash `uv` workspace or `uv.lock`.

| Task | Qibocal protocol | Reads | Writes |
| --- | --- | --- | --- |
| `CheckResonatorSpectroscopy` | `resonator_spectroscopy` | nothing | `readout_frequency` (GHz) |
| `CheckQubitSpectroscopy` | `qubit_spectroscopy` | `readout_frequency` | `qubit_frequency` (GHz) |
| `CheckRabi` | `rabi_amplitude_signal` | `qubit_frequency`, `readout_frequency` | `pi_amplitude` (a.u.), `pi_duration` (ns) |
| `CheckT1` | `t1_signal` | the four values above | `t1` (μs) |

Values are stored in the QDash canonical units of the Qubex tasks. The backend converts them to
Qibolab units (Hz, ns) only when it applies them to the platform, in `qdash_qibocal/units.py`.

## Install

Install the package into the environment of the QDash workflow worker, where `qdash` is already
installed. It was tested with qibocal 0.2.7, qibolab 0.2.18, and qibo 0.3.7.

```bash
uv pip install -e experimental/qdash-qibocal
```

qibocal 0.2.7 requires `plotly>=7`, and the QDash lock pins `plotly` 5, so this command upgrades
`plotly` in that environment, and the next `uv sync` removes the plugin again. qibocal 0.2.6,
the last release that accepts `plotly` 5, fails to import with qibo 0.3.7. To keep the QDash
development environment untouched, run the worker for this backend from a separate virtual
environment.

The package registers the `qdash.calibtasks` entry point `qibocal = "qdash_qibocal.tasks"`, so the
worker loads the tasks once the package is installed. The API lists them by parsing their source;
it needs the package on its import path but not Qibocal.

## Configure the backend

Enable the backend in `config/app/backend.yaml` for both the API and the worker:

```yaml
backends:
  qibocal:
    description: "Qibocal on a Qibolab emulator (experimental)"
    adapter: "qdash_qibocal.backend:QibocalBackend"
    task_modules:
      - qdash_qibocal.tasks   # optional when the entry point is installed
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

The backend reads `options` from its own entry, and a run's `CalibConfig.backend_options`
override them key by key. The supported keys are:

| Key | Default | Meaning |
| --- | --- | --- |
| `platform` | `emulator` | Qibolab platform name. |
| `runcard` | unset | Directory of Qibolab platform folders, searched before `$QIBOLAB_PLATFORMS`. |
| `nshots` | `1024` | Shots of a protocol when the task does not set `shots`. |
| `relaxation_time` | platform's | Wait between shots, in ns. |
| `qubit_map` | numeric qids as ints | QDash qid to Qibolab qubit name, such as `{"0": "q0"}`. |

Qibolab finds a platform other than `dummy` in a folder under `runcard` or `$QIBOLAB_PLATFORMS`
that holds its `platform.py` and `parameters.json`. QDash does not ship an emulator platform;
use one from your Qibolab setup. Qibolab's built-in `dummy` platform returns random data, which
is enough to check the wiring but not the fitted values.

The backend is database-only: chips live in MongoDB with no `qubex-config` tree, wiring file, or
configuration repository sync. Each task resolves its inputs from the qubit's stored calibration,
applies them to the platform just before it runs, and runs with Qibocal's platform update
disabled, so only the values QDash stores change the platform.

## Run a calibration

With a chip of the `qibocal` backend in the database, run the tasks in order with any flow that
selects the backend, for example:

```python
from qdash.calibration import OneQubit, QubitTargets, TaskCall
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context


@calibration_flow(session_name="Qibocal Emulator Bring-up")
def qibocal_bringup(username: str, chip_id: str, project_id: str | None = None):
    context = resolve_calib_context(username, chip_id, project_id=project_id, backend="qibocal")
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

Each task's sweep is a run parameter. The spectroscopy tasks sweep `frequency_width` around the
platform's current frequency unless `frequency_range` sets absolute `[start, stop, step]` values
in GHz.

## Develop

The tests replace the Qibocal session with an in-memory emulator double, so they run in the
QDash development environment without Qibocal. From the repository root:

```bash
nix develop -c uv run --no-sync pytest experimental/qdash-qibocal/tests -q
nix develop -c uv run --no-sync ruff check experimental
nix develop -c sh -c 'cd experimental/qdash-qibocal && uv run --project ../.. --no-sync ty check --python ../../.venv src tests'
```

`qdash_qibocal/runtime.py` is the only module that imports `qibocal` and `qibolab`; check a
change to it against a real install with the built-in `dummy` platform.
