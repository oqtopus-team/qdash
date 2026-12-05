---
title: "1-Qubit Calibration Scheduler"
---

`OneQubitScheduler` orders qubit or MUX targets using the chip's topology and wiring. It produces
an order; execution and hardware reservations belong to the workflow service.

## Wiring Model

MUX membership comes from the [topology](/developer-guide/architecture/square-lattice-topology/). A physical controller
module accepts commands from one process at a time, so two MUXes conflict when the modules of
their `ctrl`, `read_out`, `read_in`, and `pump` channels overlap. The scheduler colors this
conflict graph into stages (waves): MUXes in one stage share no module, so a stage can mix Box A,
Box B, and MIXED MUXes. Standalone qubits run last, one at a time.

```mermaid
flowchart LR
    targets[Qubit or MUX targets] --> modules[Modules per MUX from wiring]
    modules --> conflict_graph["Conflict graph: MUXes sharing a module"]
    conflict_graph --> color[Color each connected component]
    color --> waves[Balanced stages without shared modules]
    waves --> order[Execution order]
```

Each connected component is colored on its own: a bipartite component by 2-coloring, any other
by DSATUR. Color classes then fill the stages, largest class into the stage with the fewest
MUXes. A MUX without recognized channels conflicts with every MUX and runs in a stage of its own.
The result is deterministic. On the 64Qv3 wiring every component is a path, so all MUXes fit in
two stages.

Module IDs come from channel names, not `box.yaml`: `R21B-5` belongs to module `R21B`, and a
`<box ID>:<port>` channel to its whole box. A stage is labeled `A` or `B` when all its MUXes use
only that box type (a module name ending in `A` or `B`), otherwise `MIXED`. The label names the
stage's result key and does not constrain parallelism. Module sharing is the only modeled
conflict; see the
[hardware guidance](/user-guide/setup/qubex-backend/#check-parallel-execution-on-quel-3).

## Schedule Forms

| Method | Result |
| --- | --- |
| `generate()` | Sequential stages of parallel MUX groups |
| `generate_rounds()` | Sequential rounds, at most one qubit per MUX |
| `generate_simultaneous_spectroscopy_batches()` | Batches for a supported simultaneous operation |

The `*_from_mux()` forms expand MUX targets and apply exclusions. Spectroscopy batches report
box classification but do not split on A/B conflicts; the caller must support the batch.

## Execution Modes

| Mode | Waiting rule |
| --- | --- |
| `parallel_by_mux` | Each MUX starts its next qubit when ready |
| `parallel_by_round` | All qubits finish before the next round |
| `sequential` | One qubit at a time |
| `simultaneous_spectroscopy` | Each supported call measures a batch |

Except spectroscopy, a target runs its entire call list independently. Parallel modes do not
synchronize pulses. Templates and `BringUp` default to `parallel_by_mux`; direct one-qubit
steps default to `parallel_by_round`. Worker-pool capacity does not establish hardware capacity.

## Manual Rounds

Manual steps bypass scheduling but share validation in `src/qdash/common/manual_rounds.py`.
Rounds must cover exactly the current targets, without duplicates, and respect topology,
MUX, stage, and recognized shared-module constraints. A standalone qubit runs alone.
The API preview, pipeline preflight, and worker must enforce the same rules. See
[Manual Execution Rounds](/user-guide/manual-execution-rounds/).

## Invariants and Failure Behavior

Empty targets fail. An explicit topology must resolve; unknown qubits or unwired MUX members
fail instead of falling back to arithmetic. Legacy chips without topology keep their older
mapping behavior. Keep stage and target ordering deterministic.

## Source and Tests

The scheduler and ordering contracts live under `src/qdash/workflow/engine/scheduler/`;
`one_qubit_grouping.py` holds the box classification and the module-conflict stage partition.
`src/qdash/workflow/service/strategy.py` maps modes to execution strategies.

Run `uv run pytest tests/qdash/workflow/engine/scheduler/test_one_qubit_scheduler.py` and the
ordering tests after scheduling changes. Manual-round changes also need
`tests/qdash/common/test_manual_rounds.py` and the workflow manual-round tests.
