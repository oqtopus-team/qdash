"""How a pipeline's steps run on the hardware, from the whole pipeline down to one call.

- :mod:`.pipeline_runner` runs the steps in order, each in its own Execution.
- :mod:`.one_qubit_strategy`, :mod:`.one_qubit_stage_runner` and :mod:`.manual_rounds` turn a
  step's targets into groups that run together.
- :mod:`.parallel_tasks` runs those groups as Prefect tasks in the worker processes of
  :mod:`.dask_runner`, and :mod:`.mux_execution` handles the MUX-level tasks among them.
- :mod:`.call_runner` runs a step's calls on one target or one batch, and :mod:`.mux_calls`
  on the qubits of whole MUXes.
- :mod:`.call_results` builds the recorded results, :mod:`.call_errors` classifies the errors
  that must not be recorded or retried, and :mod:`.failure_reports` bounds the stored size.
"""
