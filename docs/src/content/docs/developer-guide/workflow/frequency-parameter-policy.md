---
title: "Frequency Parameter Policy"
---

Keep measured device frequencies separate from operational drive frequencies.

## Parameter roles

| Parameter | Meaning |
| --- | --- |
| `coarse_qubit_frequency` | Exploration estimate |
| `qubit_frequency` | Measured qubit frequency |
| `control_frequency` | Operating control drive |
| `resonator_frequency` | Measured resonator frequency |
| `readout_frequency` | Operating readout drive |

History records measurements; current calibration holds accepted values. A newer measurement
need not be accepted. Later accepted publications replace earlier ones without ranking task names.

## Qubit and control frequency

| Task | Publishes when accepted |
| --- | --- |
| Qubit spectroscopy, control-amplitude check | Coarse qubit and control frequencies |
| Adaptive Chevron, Chevron, Ramsey | Qubit and control frequencies |

Ordinary tasks prefer `control_frequency`, falling back to `qubit_frequency` only when absent.
Bring-up's control-amplitude and Adaptive Chevron tasks instead allow the coarse fallback.
Exploration never overwrites the measured qubit frequency, but can replace its operating drive.
A later task failure does not roll back earlier accepted publications.

## Resonator and readout frequency

| Task | Publishes when accepted |
| --- | --- |
| Resonator spectroscopy | Measured resonance and the same value as readout drive |
| CKP | Fitted resonance and optimized readout drive |
| Coarse readout optimization | Readout drive, without replacing resonance |

Ordinary tasks prefer `readout_frequency`, falling back to `resonator_frequency` when absent.
Repeating spectroscopy resets the drive to resonance; optimize readout again when needed.

## EF and FH frequency and configuration

EF and FH keep measured and operating frequencies separate too. Set the layout with
`ConfigureAll` in a pipeline or `ConfigureEF` in the same worker session. EF supports
`ge-ef-cr` and `ge-ef-fh`. FH requires `ge-ef-fh`. Standalone runs of `CheckEFChevron` and
`CheckFHChevron` select `ge-ef-cr` and `ge-ef-fh`, respectively.
Run ordinary `Configure` to restore `ge-cr-cr` before CR work.

Both EF chevron tasks publish `ef_frequency`, `control_frequency_ef`, and anharmonicity.
Both FH chevron tasks publish `fh_frequency` and `control_frequency_fh` and require calibrated
GE HPI and EF pi pulses. When the configured transition frequency is absent, the chevron tasks
derive the center from the GE drive for EF and from the GE and EF drives for FH. Qubex's
`x180()` can prefer existing note pulses over restored HPI or pi inputs.

The fixed tasks accept `center_frequency` in GHz and a normalized `drive_amplitude`. They
record the effective settings in task history and retain figures when a resonance estimate
falls outside the measured sweep. Set `update_calibration_parameters=False` on the task call
to retain the result without publishing it to current calibration. The **Qubit Health Check**
template (`qubit_health_check`) uses this setting for its final EF chevron.

Both FH chevron tasks check the FH frequency against the stored EF resonance when available
and estimate EC, EJ1, and EJ2 from the FH measurement and the GE and EF resonances.
A fresh run can use a calibrated drive frequency for a missing resonance if that drive
frequency was resolved without an explicit override. A snapshot re-execution requires both
recorded resonances to estimate the energies, since history stores effective drive values.
The task publishes the three energies together when the fit converges within
`maximum_harmonic_fit_residual` (0.005 GHz by default). It skips publication when the tested
starting points produce distinct energies with spectra that agree within 1 kHz. In **Latest**
mode, **Metrics** keeps showing the latest accepted energies in the selected time range.

## Runtime frequency resolution

Declare operational inputs with explicit `fallback_parameter_names`; reserve aliases for names
with the same meaning. Record the actual source and any override. An operational override is
not a physical measurement. Snapshot re-execution uses recorded effective inputs; see
[Parameter Resolution](/developer-guide/workflow/parameter-resolution/).

## Coarse readout scan settings

`CheckCoarseReadoutParams` records control/readout frequencies and amplitudes, scopes overrides
to the scan, and restores them afterward. Run parameters define the sweep and shared readout
duration. Reference amplitude must be finite and in `(0, 1]`; generated amplitudes are capped
and deduplicated.

### Coarse readout R² validation {#coarse-readout-r2-validation}

Accept outputs only when the selected scan point has finite R² strictly above 0.6 and at most 1.
Do not average points, substitute another point, or skip a missing selection. Rejection retains
diagnostics but publishes neither frequency nor amplitude. CKP has its own finite R² gate,
strictly above 0.7, and rejects invalid required fit values.

## Manual correction

Spectroscopy corrections change operational values only: resonator results allow readout
frequency/amplitude; qubit results allow control frequency/coarse control amplitude.
Measured frequencies remain experiment-owned, including when correcting from a failed result.

## YAML export

Accepted measured and operational frequencies export to separate named YAML files.
Seed import accepts operational frequency/amplitude files, never measured qubit or resonator
frequency files. Publication must be enabled and validation must pass; see
[Calibration Data Lifecycle](/developer-guide/workflow/calibration-data-lifecycle/).

Adaptive FH Chevron maps `control_frequency_fh` to the Qubex parameter file
`control_frequency_fh.yaml`. QDash records EC, EJ1, and EJ2 in task history and exposes them
through **Metrics**, which can export each selected metric as YAML.

## Implementation and tests

Declarations and publication targets live in `src/qdash/workflow/calibtasks/qubex/`.
When changing them, test input fallback, destination selection, snapshot behavior, and rejected
outputs with `task test-workflow`. The user procedure is [Task Parameters](/user-guide/task-parameters/).
