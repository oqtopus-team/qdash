"""Scheduling of two-qubit (Cross-Resonance) calibrations.

- :mod:`.scheduler`: ``CRScheduler``, which groups CR pairs that can run in parallel
- :mod:`.plugins`: the pair filters and scheduling strategies of
  ``CRScheduler.generate_with_plugins``
- :mod:`.types`: the schedule result and the MUX context the scheduler and its plugins share
- :mod:`.utils`: pure functions for direction, frequency, MUX mapping, and conflicts
"""

from qdash.workflow.engine.scheduler.cr.scheduler import CRScheduler, CRScheduleResult

__all__ = ["CRScheduleResult", "CRScheduler"]
