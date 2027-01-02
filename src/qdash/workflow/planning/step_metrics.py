"""Which call and output of a step each of its step-level metrics is read from.

A step-level metric names no call, so something has to say which of the step's calls measures
it. The rule is written once, here: lowering gives it to the gates of a ``FilterByMetric`` on
the whole step, and the step's recorded result reads its metrics by it, so a filter never
decides on another value than the one the result shows.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


@dataclass(frozen=True, slots=True)
class MetricSource:
    """A metric is what the last call of ``task_name`` reported, under the first of ``outputs``
    it has a value for. An earlier call of the task never stands in for the last one."""

    task_name: str
    outputs: tuple[str, ...]

    def call_of(self, task_names: Sequence[str], call_ids: Sequence[str]) -> str | None:
        """The ID of the call that measures it among a step's calls, given in order."""
        calls = zip(task_names, call_ids, strict=True)
        return next((c for name, c in reversed(list(calls)) if name == self.task_name), None)


BRINGUP_METRIC_SOURCES: Final[Mapping[str, MetricSource]] = MappingProxyType(
    {
        "readout_frequency": MetricSource(
            "CheckResonatorSpectroscopy", ("readout_frequency", "estimated_resonator_frequency")
        ),
        "readout_amplitude": MetricSource("CheckResonatorSpectroscopy", ("readout_amplitude",)),
        # The coarse f01 estimate; CheckAdaptiveChevron's fit gives the qubit_frequency proper.
        "coarse_qubit_frequency": MetricSource(
            "CheckQubitSpectroscopy", ("coarse_qubit_frequency",)
        ),
        "qubit_frequency": MetricSource("CheckAdaptiveChevron", ("qubit_frequency",)),
    }
)
"""The source of each of ``BRINGUP_METRICS``."""

STEP_METRIC_SOURCES: Final[Mapping[str, Mapping[str, MetricSource]]] = MappingProxyType(
    {"BringUp": BRINGUP_METRIC_SOURCES}
)
"""The sources of every step type's ``step_metrics``, by step type."""
