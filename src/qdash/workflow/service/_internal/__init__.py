"""Internal modules of the workflow service: how a calibration runs on the worker.

Import from ``qdash.workflow.service`` instead; nothing here is a public API.

Package map
-----------
- :mod:`.flows`: the Prefect system flows: a calibration spec, a single task, and an agent's
  candidate apply
- :mod:`.definitions`, :mod:`.spec_builder`: turn definitions and specs into runtime targets and
  steps
- :mod:`.runs`: the entry points every calibration goes through; they build the
  :mod:`.settings` of a run
- :mod:`.execution`: runs a run's spec on Workflow Core V2, its barrier steps, down to one
  task call
- :mod:`.pair_planning`, :mod:`.round_checks`: the two-qubit pairs a step runs and the checks
  on user-written rounds
- :mod:`.runtime`: ``CalibrationRuntime``, which owns the Executions, hardware reservation, and
  publication of one run
- :mod:`.runtime_protocol`: the part of the runtime that steps and :mod:`.execution` may use
- :mod:`.plan_approval`, :mod:`.flow_targets`, :mod:`.run_identity`, :mod:`.run_resources`:
  the checks and choices made before the first measurement
- :mod:`.lifecycle`, :mod:`.github_tasks`, :mod:`.memory_logging`: Prefect terminal hooks,
  configuration pull and push, and worker diagnostics

Calls go one way::

    flows, CalibrationSession -> runs -> execution.v2_service_runner -> steps
        -> execution -> runtime -> qdash.workflow.engine

The engine never imports the service.
"""
