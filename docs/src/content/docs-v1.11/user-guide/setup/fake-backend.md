---
title: "Fake Backend"
---

The Fake backend simulates calibration without hardware. It still saves results and calibration
values. Start with `.env.example` as described in [Setup](/v1.11/user-guide/setup/).

## What the Fake Backend Runs

**FakeBringUp** seeds the inputs required by the supported Qubex tasks. Run it first on a new
chip, or use **Fake Backend Calibration**, which includes bring-up, pulse calibration, and
coherence measurements.

### Targets of the Template

The template's `MUX_IDS` defaults to all 16 MUXes: 64 qubits. Edit it to choose fewer MUXes,
use `exclude_qids` to omit qubits, or pass `qids` without `mux_ids` for individual targets.
The execution dialog can override targets for one run. Previously saved flows retain their
own source and defaults.

## Create a Chip

As a project editor:

1. Open **Chip → Create Chip**.
2. Enter a **Chip ID**.
3. Select **Create Chip**, then **Open template** to continue to a workflow.

In this default **Create new** mode, every Fake chip uses the same 64-qubit virtual device and
**Square Lattice with MUX** topology. QDash creates virtual configuration under `CONFIG_PATH`
(the example uses `./config/qubex-config`), preserving an existing chip directory. Creation is
blocked if this configuration tree is not mounted.

When `CONFIG_PATH` already contains chip directories, select **Use existing config** instead to
register one of them as a chip. Choose the directory under **Existing configuration** and a
**Topology Template**, then select **Create Chip**; QDash uses the directory as is, without
copying or modifying its files. For the steps, see
[Register an Existing Configuration](/v1.11/user-guide/setup/qubex-backend/#register-an-existing-configuration).

For the guided path from chip creation to a result, use [Run Your First Calibration](/v1.11/user-guide/first-calibration/).
