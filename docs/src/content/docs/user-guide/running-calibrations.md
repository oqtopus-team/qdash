---
title: "Running Calibrations"
---

Run a saved workflow from **Workflow**, or one task from **Tasks**. Both require project edit
permission. Confirm the active project and chip before starting.

## Choose a Run Mode

| Goal | Start from |
| --- | --- |
| Run or schedule a task sequence | **Workflow** |
| Run one measurement | **Tasks** |
| Repeat earlier work | Its execution or task result |

## Run a Workflow

1. Open **Workflow** and choose a flow, or [create one](/user-guide/creating-workflows/).
2. Save any source changes before selecting **Execute**.
3. Review the chip and **Calibration targets**. Leave them unchanged to use saved defaults,
   or enter MUX IDs, qubit IDs, or directed **Coupling pairs** when offered.
4. Confirm **Execute**, then follow the run on **Execution**.

Target edits apply only to this run. **Use code defaults** clears them. Coupling pairs use
`control-target`, such as `0-1`; reversing a pair changes the operation. Manual-round workflows
use their saved rounds and do not accept target overrides.

## Triage a Run with the Agent

Use post-run triage to have the Agent review a workflow's failed tasks, and tasks that completed
with a quality warning, once the run ends. It is offered only when the Agent is enabled and the
workflow names a chip.

1. In **Execute Flow**, under **Agent Triage**, turn on **Enable post-run Agent Triage**.
2. Choose a mode:
   - **Triage & Reanalyze (read-only)** evaluates figures and reanalyzes data offline. It never
     measures again.
   - **Triage & Auto-Recover** may also retry the qubits that a retry can help, without asking
     for each step. Set **Max retries per qubit** (1–3); the run spends at most 4 retries in
     total. Code errors are reported, never retried.
3. Confirm **Execute**.

QDash checks the results first and opens an Agent chat only when a task failed or reported a
quality warning (for example a weak qubit peak, a frequency at the edge of its search window,
or a saturated drive amplitude), so a clean run costs no model call. Cancelled or crashed runs
are not triaged.
The run's calibration session page shows the triage status and summary; **Open triage chat**
shows the conversation to the user who started it. To triage a completed or failed run again,
or one launched without triage, select **Run Triage** (or **Triage again**) on that page; this
triage is read-only. Auto-Recover still leaves committing new calibration values to your review.

## Schedule a Workflow

Save and test the workflow with its intended default targets first; schedules use those defaults.

1. Open the saved workflow, select **Properties**, and find **Schedule**.
2. Choose **Cron** for recurring runs or **One-time** for a single future run. Times are in
   **Asia/Tokyo (JST)**. For example, `0 2 * * *` means daily at 02:00 JST.
3. For a recurring run, check **Enable schedule immediately** only when ready.
4. Select **Add Cron Schedule** or **Create One-time Schedule** and confirm it appears under
   **Active Schedules**.

Use the recurring schedule's toggle to pause it, or **Delete schedule** to remove it.
These actions do not cancel a run that has already started; inspect that run on **Execution**.

## Run One Task

1. Open **Tasks** and select a task, **Chip**, and **Qubit or coupling**.
2. Select **Reload** to check hardware availability and load inputs.
3. Review **Input parameter overrides** and **Run parameters**.
4. Enable **Reconfigure hardware first** if the saved configuration must be applied first.
5. Enable **Update calibration values** only if successful outputs should become current values.
6. Select **Run task** and follow **Results**.

An occupied hardware resource blocks the run. See [Task Parameters](/user-guide/task-parameters/) for
input resolution and exploratory runs.

## Monitor a Run

On **Execution**, open a run or task to inspect status, progress, parameters, and artifacts.
For a pipeline, each step reached has its own execution, including filters and schedule
generation. Open its calibration session to see the pipeline status and step outcomes.
Cancellation requests can take time to stop an uninterruptible hardware operation.

**Group sessions** collects runs under their calibration objective or agent session. Expand a
row to inspect its runs. **Open** and **Closed** describe whether an objective accepts more work,
not whether it succeeded. Runs started without an objective get an **Automatic** session.
QDash closes these sessions after all their work ends, including failed or cancelled runs.
An agent's automatic session stays open until the agent and its in-flight operations end.
Closure can take longer than a minute; no additional setting is needed.

Objectives you create remain open until you close them. To continue a closed objective, create
a new session. If an automatic session stays open, inspect its runs for retries, uncertain launch
outcomes, or missing status. Resolve uncertainty before closing it manually; closing does not
stop work that may already have started.

Switch to **Calibration sessions** to find objectives. Their pages show runs, recorded search
progress, and an **Audit** with **Export JSON**. Recommendations are recorded statements;
they do not prove which values are currently on hardware. Missing evidence is **Not recorded**.

For agent sessions, use **Open session graph** and follow
[Agent Calibration](/user-guide/agent-calibration/#follow-a-session-on-the-execution-page).

## Inspect a Result

Use **Task Results** to search by chip, task, execution, target, or status. Open a result for
its figures, raw data, and notes. See [Reviewing and Sharing Results](/user-guide/reviewing-results/).

## Edit Workflow Configuration

Use **Config** for Qubex files. Save local changes before pulling or creating a pull request;
pulling can replace the working copy.
