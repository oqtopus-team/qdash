"""How a run's steps execute on the hardware, from the whole run down to one call.

- :mod:`.v2_service_runner` runs a run's calibration spec on Workflow Core V2, each segment
  and barrier in its own Execution; :mod:`.step_records` builds the plan and the step
  records it shares with the barriers, and :mod:`.v2_worker_factory` the worker resources.
- A barrier that runs on the step runtime (a MUX-level bring-up, a ``parallel_batch`` or
  ``simultaneous_spectroscopy`` step) groups its targets with :mod:`.one_qubit_strategy` and
  :mod:`.one_qubit_stage_runner`.
- :mod:`.parallel_tasks` runs those groups as Prefect tasks in the worker processes of
  :mod:`.dask_runner`, and :mod:`.mux_execution` handles the MUX-level tasks among them.
- :mod:`.call_runner` runs a step's calls on one target or one batch, and :mod:`.mux_calls`
  on the qubits of whole MUXes.
- :mod:`.call_results` builds the recorded results, :mod:`.call_errors` classifies the errors
  that must not be recorded or retried, and :mod:`.failure_reports` bounds the stored size.

Barrier calls go one way::

    v2_service_runner -> steps.* -> one_qubit_strategy
        -> one_qubit_stage_runner, parallel_tasks -> mux_execution
        -> mux_calls -> call_runner -> the runtime

:mod:`.v2_service_runner` and :mod:`.step_records` are the only modules that work on the
whole ``CalibrationRuntime``. The others receive the ``StepRuntime`` of
:mod:`qdash.workflow.service._internal.runtime_protocol`, except :mod:`.parallel_tasks`,
which opens a borrowed runtime in each worker process.
"""
