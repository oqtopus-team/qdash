---
name: qdash-chip-bringup
description: Plan and run first-time QDash bring-up of MUXes with the box_setup, bringup, and check_waveform flow templates, from capture delay correction through resonator and qubit spectroscopy to a first qubit frequency. Use when the user wants a new chip, a new cooldown, or MUXes brought up ("bring up MUX0"), or their readout or qubit frequencies are not yet known; the skill checks the current state first. Not for chips that already have calibrated pulses; use qdash-one-qubit-calibration for those.
license: Apache-2.0
---

# QDash Chip Bring-up

Bring-up finds what later calibration assumes: a capture window that contains the readout
pulse, a readout frequency and amplitude for each resonator, and a coarse qubit frequency and
control amplitude for each qubit. The goal is reached when every selected qubit has those
values and can enter the coarse stage of `qdash-one-qubit-calibration`.

Before planning or execution, load the `qdash` skill for the shared execution paths and
approval scope. In the hosted Agent, call `read_skill` with `name: "qdash"`; in pi CLI,
read the `qdash` skill file at the path supplied by skill discovery.

## Decide whether bring-up applies

Start from the chip's state, not the user's wording. Use `qdash_list_cooldowns` and
`qdash_list_cooldown_wiring_events` to see whether the cooldown or wiring is new, and
`qdash_get_chip_metrics` or `qdash_list_task_results` to see whether the selected qubits already
have readout and qubit frequencies from the current cooldown.

- Missing or no longer valid readout or qubit frequencies: select the bring-up procedures
  needed to establish them. A new cooldown or wiring change calls for reassessing capture delay,
  readout settings, and frequency validity; it does not by itself require every procedure.
- Values exist and coarse calibration ran recently: skip bring-up and use
  `qdash-one-qubit-calibration` instead. Re-running bring-up replaces working values with
  spectroscopy estimates.
- Only some qubits lack values: run bring-up for their MUXes, not for the whole chip.

## Retrieve the templates

List the templates with `qdash_query` action `flow_templates`, and read one with action
`flow_template` and its `templateId`. Check `qdash_list_flows` for a flow the user already saved
from a template; run that flow when it matches the plan. Read each task's purpose and
prerequisites with `qdash_get_calibration_catalog` and `taskNames`, and its physics, expected
figures, and failure modes with `qdash_get_task_knowledge`.

Available procedures and their ordering conditions:

1. `box_setup` runs `ConfigureAll` once for the selected MUXes, then `CorrectCaptureDelay` once
   per MUX. It uses a fixed readout tone, so it needs no readout calibration, and it writes the
   capture delay files that later sessions reload. QuEL-1 and QuEL-3 are supported. Run it first
   when the capture delay is unknown or the readout boxes changed.
2. `bringup` runs `ConfigureAll` once for the selected MUXes, then `CheckResonatorSpectroscopy`
   once per MUX on the representative qubit, then `CheckQubitSpectroscopy`,
   `CheckControlAmplitude`, and `CheckAdaptiveChevron` for each qubit. It does not reconfigure
   hardware between measurement tasks; the next flow's `Configure` applies the new values.
3. `check_waveform` runs `CheckWaveform` to inspect the captured readout waveform. Use it to
   confirm the capture window after `box_setup`, or when readout looks wrong.

`box_setup` and `bringup` require `mux_ids` and ignore `qids`; `exclude_qids` removes qubits
from the selected MUXes. `check_waveform` accepts either `mux_ids` or `qids`. The resonator
assignment order within a MUX can differ between chip designs; the `bringup` template's code
explains when to override it, so read it before a chip type runs for the first time.

## Move on or stop

After each run, use `qdash_wait_execution`, then call
`qdash_build_execution_triage_context` with the execution ID. It returns the failed and warned
tasks per qubit with their upstream tasks, MUX siblings, unclaimed resonator candidates,
downstream skips, chip-scoped provenance history, wiring, and figure handles in one call. Read
single results further with `qdash_get_task_result` and `qdash_get_task_figures`.

- Move on to the next template, and finally to the coarse stage, only for qubits whose tasks
  completed with values that the task knowledge accepts.
- When `CheckResonatorSpectroscopy` fails for a MUX, its qubits have no readout basis. Report it
  and do not continue that MUX into qubit spectroscopy or coarse calibration.
- When the spectroscopy or Chevron of a qubit fails, report the qubit with its figures and
  continue the other qubits. Inspect evidence and task knowledge before proposing a changed
  range. Wiring, attenuation, and frequency assignment are possible causes; use
  `qdash_get_cooldown_wiring` when relevant. Retry only within the approved scope and bounds,
  and request guidance when the evidence does not support a next step.

Report each MUX and qubit as ready, failed at a named task, or not run, with execution links.

## Qubit without a response

When `CheckResonatorQubitMapping` or a qubit spectroscopy finds no response for one qubit while
its MUX siblings map, separate the causes in this order before giving the qubit the cause
`device`. Take each piece from `qdash_build_execution_triage_context`.

1. Resonator punch-out: evaluate the upstream `CheckResonatorSpectroscopy` figure of the MUX
   and tell three cases apart.
   - A resonator for this slot that shifts with power (punches out) couples to a live qubit.
     Look for the cause in the control line, crosstalk, wiring, or multiplexing (steps 2 to 4).
   - A resonator for this slot that stays a vertical bare line with no dispersive punch-out,
     while the other resonators of the MUX punch out, is alive on the feedline but sees no
     qubit shift. That is direct evidence of a dead or uncoupled qubit.
   - No resonator signal at all, or no punch-out for any resonator of the MUX, means the readout
     basis, the shared readout chain, or its attenuation is missing, not the qubit.
2. Mapping crosstalk or control line: look at `mux.unclaimed_candidates` and the siblings'
   claimed frequencies. An unclaimed candidate that punched out, next to a qubit with no
   response, points to drive crosstalk, a swapped or broken control line, or a wiring anomaly
   (see the `cooldown.wiring` entries), rather than a dead qubit. A response seen only when a
   sibling is driven is crosstalk.
3. Chip-scoped history: read the qubit's `provenance.parameter_history`, which holds only this
   chip's versions. A qubit that responded on this chip before, near the unclaimed candidate,
   is unlikely to be dead. Never compare against another chip's history of the same qid.
4. Multiplexed or single pair: when the mapping ran with `multiplex_readout`, propose (or, in an
   approved recovery, run) the same qubit with the unclaimed candidate as a single pair. A
   response in the single pair only is a multiplexing effect, not the qubit.
5. Classify each qubit as one `(cause, status)` pair of `qdash_submit_triage_report`, and use no
   other labels:
   - A retry maps it: `parameter` with `resolved_by_retry`, only in an approved recovery that
     ran the retry. A retry you would run but may not (a read-only triage) is `parameter` with
     `action_proposed` and a `run_task` proposed action.
   - Offline reanalysis finds the feature: `analysis` with `resolved_by_reanalysis`; a
     reanalysis you would run but did not is `analysis` with `action_proposed` and a
     `reanalyze_result` proposed action.
   - An analysis error: `software` with `needs_human`.
   - `hardware` with `needs_human` takes precedence over `device` when no resonator is visible
     for the slot, when the whole MUX has no resonator signal or no punch-out (a missing readout
     basis or a shared readout failure), when an unclaimed resonator for the slot punches out, or
     when the evidence points to wiring. When the single-pair check of step 4 has not run,
     propose it instead: `hardware` with `action_proposed` and a `run_task` proposed action.
   - Conflicting evidence, for example an earlier live response in this chip's history:
     `inconclusive` with `needs_human`.
   - Otherwise, with a resonator visible for the slot and the MUX siblings punching out, give
     it `device` with `no_action_needed` (exclude the qubit) when either holds:
     - its resonator is a clear vertical bare line with no punch-out, and
       `CheckResonatorQubitMapping` shows no response on that column, unless available
       chip-scoped history shows an earlier live response. This holds even when that resonator
       is still in `unclaimed_candidates`, provenance is disabled, or no single-pair check has
       run.
     - no resonator punches out for it, no candidate is left, the chip's history shows no
       earlier response, and the single-pair check shows nothing.

## Triage, offline reanalysis, and recovery

Triage spectroscopy results from their outputs before spending evaluations or hardware time.

1. Fast path: a qubit whose tasks completed with `f01_quality_level` of 3 or more, an
   `optimal_power` below -10 dB, a `coarse_control_amplitude` below 0.8, and no downstream
   failure is clean. Move it on without calling `qcal_evaluate`; a clean qubit the gate flagged
   only for a borderline warning is `false_alarm` with `no_action_needed`.
2. Inspect the rest: a failed spectroscopy, `f01_quality_level <= 2`, `optimal_power >= -10 dB`,
   `coarse_control_amplitude >= 0.8`, or a failure in `CheckControlAmplitude` or
   `CheckAdaptiveChevron`. Fetch the spectroscopy figure (`qdash_get_task_figures` or
   `qdash_build_qcal_evidence`) and evaluate it with `qcal_evaluate`; for these 2D heatmaps
   prefer `use_examples: false`. Fetch each figure once: for a figure already in the
   conversation, pass its `task_id` (and `figure_index`, for example `0` for the marked plot)
   to `qcal_evaluate` instead of calling `qdash_get_task_figures` again.
   The marked plot's overlays can hide a resonator punch-out or the f01 line. When the result
   lists two figures, fetch both (`qdash_build_qcal_evidence` with `maxFigures: 2`, or
   `qdash_get_task_figures` with `index` 0 and 1) and pass `task_id` with
   `figure_indices: [1, 0]`: the raw plot first, unobstructed, then the marked plot to check
   the marker placement. When it lists only one figure, the analysis failed before marking it
   and index 0 is the raw plot: evaluate that figure with `task_id` and `figure_index: 0`.
3. Reanalyze offline when the evaluation reports `UNSUPPORTED_F01_MARKER` or
   `FALSE_OR_MISASSIGNED_PEAK` and the figure shows a real feature: call
   `qdash_reanalyze_qubit_spectroscopy` or `qdash_reanalyze_resonator_spectroscopy` with the
   result's `sourceTaskId` and adjusted `parameters` (for example `f01_height_min`, `top_power`,
   or the binarization thresholds for f01; the power region, `bare_shift_estimator_type`, or
   `resonator_assignment_order` for resonators). When a spur or edge noise is picked instead of
   the real feature, pass `frequencyMin` and `frequencyMax` (GHz) around the feature to exclude
   it without measuring again; the returned figure shows only that window. Call `qcal_evaluate` again only when the
   reanalysis returns an image. When PNG rendering fails (the result reports `image_error`),
   do not call `qcal_evaluate`, because it would evaluate an older stored figure of the task:
   keep the outputs as unverified candidates and report the rendering failure. Change one or two
   parameters per attempt. Stop after a few attempts and measure again, or request guidance,
   when no setting marks the feature. A reanalysis whose evaluated figure marks the feature is
   `analysis` with `resolved_by_reanalysis`; name the confirming run of step 4 as the finding's
   next step.
4. Confirm a verified candidate on hardware with a targeted Stored Plan before relying on it.
   Build a short spec, store it with `qdash_create_calibration_plan`, and run it with a direct
   `qdash_run_calibration` call and its `planId`:
   - A reanalyzed qubit: `CheckControlAmplitude` with
     `input: {"control_frequency": <coarse_qubit_frequency>, "coarse_control_amplitude": <coarse_control_amplitude>}`,
     then `CheckAdaptiveChevron`. When both complete, they store the refined outputs:
     `coarse_qubit_frequency` and `coarse_control_amplitude` from `CheckControlAmplitude`, then
     `qubit_frequency` and `control_amplitude` from `CheckAdaptiveChevron`.
   - A reanalyzed resonator: `CheckQubitSpectroscopy` with
     `input: {"readout_frequency": <readout_frequency>, "readout_amplitude": <readout_amplitude>}`.
     The task uses the overrides for the acquisition only and stores only its own outputs
     (`coarse_qubit_frequency`, `f01_repr_db`, `f01_quality_level`, `coarse_control_amplitude`),
     not the overridden `readout_frequency` and `readout_amplitude`. After this confirmation the
     readout pair stays
     unstored in QDash until it is stored separately, for example by a resonator spectroscopy
     rerun or a manual update; say so in the report.

   Reanalysis writes nothing; only the confirming run's completed tasks store their outputs.
   Report which values came from reanalysis, which run confirmed them, and which confirmed
   values QDash still does not store.

### Report a triage

A triage ends with one `qdash_submit_triage_report` call holding one finding per flagged qubit,
then the written report. Classify a flagged task this skill and its task knowledge do not cover
from what you can observe: its error, outputs, figures, and MUX siblings. Only when that cannot
separate the causes, report it `inconclusive` (or with `confidence: low`) and `needs_human`, and
list what is missing in `evidence_gaps`.

## Running

Saved flows run with `qdash_execute_flow`; a template the user has not saved can be saved with
`qdash_save_flow` or reproduced as a calibration run as the `qdash` skill describes. Both paths are
confirmation-gated, take the project execution lock, and write the results of completed tasks to
QDash directly, including for qubits whose later tasks fail. Run a sequence the user approved
template by template, and inspect each result before starting the next.

Use a calibration run in place of a template only after checking that it preserves the template's
configuration, session boundaries, target selection, failure filtering, and coupling schedule
semantics. Validate the resulting spec with `qdash_validate_calibration_spec` before execution. If those
semantics cannot be represented, use the saved template flow.

## Workflow feedback

If the researcher says opening each MUX plot separately to compare resonators
is tedious in QDash, finish the task first. Follow `qdash-feedback` only if feedback is available.
