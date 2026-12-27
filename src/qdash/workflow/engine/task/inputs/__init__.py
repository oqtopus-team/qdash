"""What a task runs with: its calibration inputs and run parameters, resolved before ``run``.

- :mod:`.parameter_resolver`: applies snapshot and explicit overrides, validates the inputs,
  and resolves the run parameters
- :mod:`.plugin_overrides`: applies the overrides a plugin before-hook returned
- :mod:`.snapshot_loader`: reads the parameters of the execution a re-execution repeats
- :mod:`.snapshot_parameters`: pure functions that turn those parameters into overrides
"""
