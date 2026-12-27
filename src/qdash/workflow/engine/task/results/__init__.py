"""What happens to a task's measured results, after ``run``.

Accept:

- :mod:`.measurement_values`: the finite-value rules every stage shares
- :mod:`.result_processor`: checks the outputs, R², and fidelity
- :mod:`.postprocess_policy`: decides whether one qid's outputs are stored
- :mod:`.publication`: maps outputs to the calibration parameters they publish

Store:

- :mod:`.artifacts`: saves figures and raw data
- :mod:`.result_saver`: writes accepted outputs to the database and backend parameter files
- :mod:`.history_recorder` and :mod:`.provenance_recorder`: record task results and lineage
- :mod:`.mux_distributor`: gives a representative qubit's result to the rest of its MUX
"""
