"""What a task asks the ``minimal_lab`` controller to run, and what comes back.

A task builds an :class:`ExperimentRequest` for the experiment it measures and runs it through
:meth:`~qdash_minimal_lab.backend.session.MinimalLabSession.run`, which hands it to the session's
:class:`ControllerRunner` and returns an :class:`ExperimentResult`. Every task uses the same
generic ``run``, so a new task adds its own request builder and nothing to the session or the
runner interface; the runner dispatches on :attr:`ExperimentRequest.experiment`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol, TypeAlias

from qdash_minimal_lab.backend.config import (
    MinimalLabConfig,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


@dataclass(frozen=True)
class ExperimentRequest:
    """One experiment a task asks the controller to run.

    Attributes:
        experiment: What to run, such as ``"t1"``; the runner dispatches on it.
        qid: The target qubit.
        axis: The sweep's name with its unit, such as ``"delay_us"``.
        sweep: The swept values, in the unit ``axis`` names.
        shots: Shots per sweep point.
        parameters: The resolved calibration values the experiment needs, each named with
            its unit, such as ``{"qubit_frequency_ghz": 5.0}``. The request keeps a read-only
            copy, so changing the caller's mapping later never changes a built request.
    """

    experiment: str
    qid: str
    axis: str
    sweep: tuple[float, ...]
    shots: int
    parameters: Mapping[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Replace ``parameters`` with a read-only snapshot."""
        object.__setattr__(self, "parameters", MappingProxyType(dict(self.parameters)))


class ControllerRunner(Protocol):
    """What the session needs from a connected controller: the mock, or your SDK's client."""

    def run(self, request: ExperimentRequest) -> Sequence[float]:
        """Run ``request`` and return the measured value at each sweep point."""

    def close(self) -> None:
        """Disconnect from the controller."""


RunnerFactory: TypeAlias = Callable[[MinimalLabConfig], ControllerRunner]
"""Builds the runner of an opening session from the backend configuration."""


@dataclass(frozen=True)
class ExperimentResult:
    """One measurement's pre-fit signal and the sweep it was taken over.

    Attributes:
        qid: The measured qubit.
        experiment: What was measured, such as ``"t1"``.
        axis: The sweep's name with its unit, such as ``"delay_us"``.
        sweep: The swept values, in the unit ``axis`` names.
        signal: The measured value at each sweep point.
        shots: Shots per sweep point.
    """

    qid: str
    experiment: str
    axis: str
    sweep: tuple[float, ...]
    signal: tuple[float, ...]
    shots: int
