---
type: qdash.calibration-task
profile: qdash-calibration/v1
name: CheckRabi
category: one_qubit
---
# CheckRabi

Drives the qubit with a sweep of pulse amplitudes at the stored readout frequency and plots the
excited-state population against the amplitude. The amplitude of the first maximum is the
pi-pulse amplitude.

## Expected plot

A sine-squared rise from zero population to a maximum close to 1 within the sweep.

## Common failures

- Flat trace near zero: the readout frequency is off resonance; next: run CheckResonator again.
- Maximum at the sweep edge: the pi pulse lies beyond `amplitude_stop`; next: widen the sweep.
