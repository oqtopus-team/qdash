---
name: qdash-calibration-flows
description: Write or change a QDash calibration flow in Python, with targets, ordered steps, and task calls run through CalibrationSession. Use when editing a QDash workflow template, a saved flow in the QDash workflow editor, or a calibration launched from the Python SDK.
---

# QDash calibration flows

A QDash flow selects targets, then runs ordered steps whose task calls measure and publish
calibration values. Full guide:
https://oqtopus-team.github.io/qdash/developer-guide/workflow/quickstart/

## Start from a template

Copy the closest template rather than writing a flow from scratch. On a deployment, open
**Workflow**, create a flow from a template, and save it under a new name:
https://oqtopus-team.github.io/qdash/user-guide/creating-workflows/

Try changes on a Fake backend deployment first; it needs no hardware.

## Shape of a flow

```python
from qdash.calibration import CustomOneQubit, QubitTargets, TaskCall
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context


@calibration_flow(session_name="Coherence check")
def coherence(username: str, chip_id: str, qids: list[str],
              flow_name: str | None = None, project_id: str | None = None):
    context = resolve_calib_context(username, chip_id, project_id=project_id)
    session = CalibrationSession.from_context(context)
    return session.run(
        targets=QubitTargets(qids),
        steps=[CustomOneQubit(
            step_name="coherence",
            tasks=[TaskCall(name="Configure"), TaskCall(name="CheckT1")],
        )],
    )
```

- Keep `username`, `chip_id`, `flow_name`, and `project_id` in the signature; QDash injects them.
  Do not forward `flow_name` to `session.run()`.
- Keep `@calibration_flow`: its hooks finalize interrupted runs and release hardware reservations.
- Choose targets with `MuxTargets`, `QubitTargets`, `CouplingTargets`, `AllMuxTargets`, or
  `AllQubitTargets`. Coupling pairs are directed, `control-target`.
- Give repeated tasks distinct call IDs and repeated steps distinct step IDs:
  https://oqtopus-team.github.io/qdash/developer-guide/workflow/task-calls/

## Task settings

Set `run`, `input`, and `update_calibration_parameters` on each `TaskCall`. Only accepted, published
outputs become later tasks' inputs:
https://oqtopus-team.github.io/qdash/developer-guide/workflow/parameter-resolution/

`update_calibration_parameters` defaults to `True`. Set it to `False` for an exploratory run so it
keeps results and artifacts without changing shared calibration values. The cross-resonance tasks
can still update the Qubex calibration note:
https://oqtopus-team.github.io/qdash/developer-guide/workflow/cross-resonance-tasks/

## From a script

To launch over HTTP instead of on the server, use the Python SDK, which takes the same targets,
steps, and task calls:
https://oqtopus-team.github.io/qdash/reference/clients/python/#run-a-calibration
