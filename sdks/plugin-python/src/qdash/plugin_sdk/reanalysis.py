"""Preview re-analysis of a task's raw figure or raw data, offered by the task's backend.

QDash's reanalysis endpoints load the raw figure a task result stored, or validate one the
caller sends, and pass it to the analyzer that a backend's :class:`ReanalysisSpec` lists for
the task. An analyzer registered with ``reads_raw_data=True`` reads the raw-data files the
task result stored, such as NetCDF files, instead of a figure, so it can re-fit a task offline.
The analyzer re-runs the task's analysis with the caller's overrides and returns the marked
figure and the outputs the task would publish. QDash renders the response and never writes
the result to the database.

Figures are Plotly figures. This package does not depend on Plotly, so they are typed as
``Any``; an analyzer imports Plotly itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from qdash.plugin_sdk.manifest import BackendCapability

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

__all__ = [
    "ReanalysisInputError",
    "ReanalysisOutput",
    "ReanalysisParameterError",
    "ReanalysisQubitError",
    "ReanalysisRequest",
    "ReanalysisResult",
    "ReanalysisSpec",
    "TaskReanalyzer",
]


class ReanalysisInputError(Exception):
    """The figure or the overrides cannot be analyzed as asked.

    QDash returns the message to the caller as an HTTP 422 detail, so it must not quote
    server paths or stored values.
    """


class ReanalysisQubitError(ReanalysisInputError):
    """The requested qubit ID cannot be analyzed; QDash answers HTTP 400 with the message."""


class ReanalysisParameterError(Exception):
    """An analysis setting built from the overrides and stored run parameters is invalid.

    The message may quote stored run-parameter values, so QDash logs it and returns a
    generic HTTP 422 detail instead.
    """


@dataclass(frozen=True)
class ReanalysisRequest:
    """What QDash asks an analyzer to re-analyze.

    Attributes:
        qid: The qubit the caller asked about, such as ``"5"``.
        figure: A Plotly figure whose first trace is the task's raw heatmap. QDash builds a
            fresh figure for each request, so the analyzer may modify it. ``None`` for an
            analyzer registered with ``reads_raw_data=True``, which reads
            ``raw_data_paths`` instead.
        run_parameters: The run parameters the stored task result recorded, each a mapping
            with at least ``value``; empty for a figure the caller sent.
        overrides: The caller's analysis settings by name. ``None`` means the caller left
            the setting to the stored run parameter or the analysis default.
        source_task_id: The task result the figure comes from, or ``None`` for a figure the
            caller sent.
        raw_data_paths: Local paths of the raw-data files the stored task result recorded,
            such as NetCDF files written by a ``NetCDFDataModel``, in the order the task
            stored them. Only files that exist are listed; empty for a figure the caller
            sent. The analyzer only reads them, and its error messages must not quote them.
        input_parameters: The input parameters the stored task result recorded, each a
            mapping with at least ``value`` and usually ``unit``; empty for a figure the
            caller sent.
    """

    qid: str
    figure: Any
    run_parameters: Mapping[str, Any] = field(default_factory=dict)
    overrides: Mapping[str, Any] = field(default_factory=dict)
    source_task_id: str | None = None
    raw_data_paths: tuple[str, ...] = ()
    input_parameters: Mapping[str, Any] = field(default_factory=dict)

    def stored_value(self, name: str, default: Any = None) -> Any:
        """A stored run parameter's ``value``, or ``default`` when it is not stored."""
        stored = self.run_parameters.get(name)
        if isinstance(stored, dict) and "value" in stored:
            return stored["value"]
        return default

    def stored_input_value(self, name: str, default: Any = None) -> Any:
        """A stored input parameter's ``value``, or ``default`` when it is not stored.

        A stored ``None`` is returned as ``default``: it means the input was missing.
        """
        stored = self.input_parameters.get(name)
        if isinstance(stored, dict) and stored.get("value") is not None:
            return stored["value"]
        return default

    def setting(self, name: str, default: Any = None) -> Any:
        """The caller's override, then the stored run parameter, then ``default``."""
        value = self.overrides.get(name)
        if value is not None:
            return value
        return self.stored_value(name, default)


@dataclass(frozen=True)
class ReanalysisOutput:
    """One output parameter the re-analysis estimated.

    Attributes:
        name: Output parameter name, as the task publishes it.
        value: Estimated value.
        unit: Unit of ``value``, such as ``"GHz"``.
    """

    name: str
    value: float
    unit: str = ""

    def __post_init__(self) -> None:
        """Reject an empty name.

        Raises:
            ValueError: The name is empty.
        """
        if not isinstance(self.name, str) or not self.name.strip():
            msg = "ReanalysisOutput name must be a non-empty string"
            raise ValueError(msg)


@dataclass(frozen=True)
class ReanalysisResult:
    """The marked figure and the outputs of one re-analysis.

    Attributes:
        figure: The marked Plotly figure to show the caller.
        outputs: The output parameters the task would publish, in display order.
    """

    figure: Any
    outputs: tuple[ReanalysisOutput, ...] = ()


@dataclass(frozen=True)
class TaskReanalyzer:
    """The analyzer of one task's results.

    Attributes:
        task_name: Name of the task whose results the analyzer re-analyzes, such as
            ``"CheckResonatorSpectroscopy"``.
        analyze: Re-runs the task's analysis. Raises :class:`ReanalysisInputError` for a
            figure or override the caller can correct, and :class:`ReanalysisParameterError`
            for invalid analysis settings.
        reads_raw_data: Whether the analyzer reads the stored raw-data files
            (``ReanalysisRequest.raw_data_paths``) instead of a raw figure. QDash then loads
            no figure, passes ``figure=None``, and refuses a figure the caller sends.
    """

    task_name: str
    analyze: Callable[[ReanalysisRequest], ReanalysisResult]
    reads_raw_data: bool = False

    def __post_init__(self) -> None:
        """Reject an empty task name and an analyzer that is not callable.

        Raises:
            ValueError: The task name is empty.
            TypeError: ``analyze`` is not callable, or ``reads_raw_data`` is not a bool.
        """
        if not isinstance(self.task_name, str) or not self.task_name.strip():
            msg = "TaskReanalyzer task_name must be a non-empty string"
            raise ValueError(msg)
        if not callable(self.analyze):
            msg = f"TaskReanalyzer {self.task_name!r} analyze must be callable"
            raise TypeError(msg)
        if not isinstance(self.reads_raw_data, bool):
            msg = f"TaskReanalyzer {self.task_name!r} reads_raw_data must be a bool"
            raise TypeError(msg)


@dataclass(frozen=True)
class ReanalysisSpec(BackendCapability):
    """The backend re-analyzes the stored raw figures of some of its tasks.

    Attributes:
        analyzers: One analyzer per task name.

    Raises:
        TypeError: ``analyzers`` is not a tuple of ``TaskReanalyzer``.
        ValueError: Two analyzers name the same task.
    """

    analyzers: tuple[TaskReanalyzer, ...] = ()

    def __post_init__(self) -> None:
        """Reject a malformed analyzer list and repeated task names."""
        if not isinstance(self.analyzers, tuple) or not all(
            isinstance(analyzer, TaskReanalyzer) for analyzer in self.analyzers
        ):
            msg = "ReanalysisSpec analyzers must be a tuple of TaskReanalyzer"
            raise TypeError(msg)
        names = [analyzer.task_name for analyzer in self.analyzers]
        if len(set(names)) != len(names):
            msg = "ReanalysisSpec lists a task more than once"
            raise ValueError(msg)

    def analyzer_for(
        self, task_name: str
    ) -> Callable[[ReanalysisRequest], ReanalysisResult] | None:
        """The analyzer of ``task_name``'s results, or ``None`` when the spec has none."""
        reanalyzer = self.reanalyzer_for(task_name)
        return reanalyzer.analyze if reanalyzer is not None else None

    def reanalyzer_for(self, task_name: str) -> TaskReanalyzer | None:
        """The registration of ``task_name``'s analyzer, or ``None`` when the spec has none."""
        for analyzer in self.analyzers:
            if analyzer.task_name == task_name:
                return analyzer
        return None
