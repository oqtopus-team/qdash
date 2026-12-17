---
type: qdash.calibration-task
profile: qdash-calibration/v1
name: CheckFrozenT1
category: one_qubit
---
# CheckFrozenT1

Measures the energy relaxation time of a qubit frozen at plugin SDK API 1.0.0.

## Expected plot

An exponential decay of the excited-state population against the delay.

## Common failures

- Flat trace: the qubit frequency is wrong; next: run the frequency calibration again.
