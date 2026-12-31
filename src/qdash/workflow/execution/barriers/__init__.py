"""The step runtime's barriers: the steps the scheduler does not run itself.

A ``BringUp`` with a MUX-level task (in any execution mode) and a ``OneQubit`` or
``BringUp`` step in a hardware mode (``parallel_batch``, ``simultaneous_spectroscopy``) run
here, as barriers of the run, on the owner's ``CalibrationRuntime``:

- :mod:`.one_qubit_strategy` picks the strategy of a step's execution mode and runs its
  stages, MUX groups, rounds, or chunks.
- :mod:`.parallel_tasks` runs those groups as Prefect tasks in the worker processes of
  :mod:`qdash.workflow.execution.dask_cluster`, and :mod:`.mux_execution` handles the
  MUX-level tasks among them.
- :mod:`.call_runner` runs a step's calls on one target or one batch, and :mod:`.mux_calls`
  on the qubits of whole MUXes; :mod:`qdash.workflow.execution.call_results` builds the
  recorded results.
- :mod:`.one_qubit_layout` groups a step's MUXes and qubits into the stages, rounds and
  batches that share no hardware.
- :mod:`.step_runtime` is the part of the runtime these modules and the steps use.

Calls go one way::

    service.barriers -> one_qubit_strategy -> parallel_tasks -> mux_execution
        -> mux_calls -> call_runner -> the runtime (StepRuntime)

None of them imports the service (``tests/infra/test_architecture_boundaries.py``): a
worker process borrows its owner's runtime through the opener the owner's runtime provides
(``StepRuntime.worker_session_opener``), which each submitted task carries along.
"""
