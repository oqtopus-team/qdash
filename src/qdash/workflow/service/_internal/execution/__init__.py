"""How a run's steps execute on the hardware, from the whole run down to one call.

- :mod:`.steps_runner` runs the steps in order, each in its own Execution.
- :mod:`.one_qubit_strategy`, :mod:`.one_qubit_stage_runner` and :mod:`.manual_rounds` turn a
  step's targets into groups that run together.
- :mod:`.parallel_tasks` runs those groups as Prefect tasks in the worker processes of
  :mod:`.dask_runner`, and :mod:`.mux_execution` handles the MUX-level tasks among them.
- :mod:`.call_runner` runs a step's calls on one target or one batch, and :mod:`.mux_calls`
  on the qubits of whole MUXes.
- :mod:`.call_results` builds the recorded results, :mod:`.call_errors` classifies the errors
  that must not be recorded or retried, and :mod:`.failure_reports` bounds the stored size.

Calls go one way::

    steps_runner -> steps.* -> one_qubit_strategy, manual_rounds
        -> one_qubit_stage_runner, parallel_tasks -> mux_execution
        -> mux_calls -> call_runner -> the runtime

:mod:`.steps_runner` is the only module that works on the whole ``CalibrationRuntime``. The
others receive the ``StepRuntime`` of :mod:`qdash.workflow.service._internal.runtime_protocol`,
except :mod:`.parallel_tasks`, which opens a borrowed runtime in each worker process.
"""
