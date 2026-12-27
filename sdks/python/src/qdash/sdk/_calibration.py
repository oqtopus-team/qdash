"""Calibration on one chip: ``Chip.validate_calibration``, ``Chip.calibrate`` and the run.

The primary entry point is :class:`qdash.sdk.CalibrationSession`, which runs calibrations in a
named session and returns a :class:`~qdash.calibration.CalibrationResult`. ``Chip`` remains as
the earlier front door: each call starts a calibration in an automatic session of its own.

These are a front door over :class:`~qdash.sdk.CalibrationRuns`: a
:class:`~qdash.sdk.calibration_spec.CalibrationSpec` is sent as it is, or ``targets`` and ``steps`` become
one, and validation, dispatch and waiting are those of the calibration runs.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, overload

from typing_extensions import override

from qdash.sdk._runs import Run
from qdash.sdk.calibration_spec import CalibrationSpec

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pydantic import BaseModel

    from qdash.calibration import CalibrationTargets
    from qdash.sdk._calibration_runs import CalibrationRuns
    from qdash.sdk._generated.types.execute_calibration_run_response import (
        ExecuteCalibrationRunResponse,
    )
    from qdash.sdk._generated.types.validate_calibration_spec_response import (
        ValidateCalibrationSpecResponse,
    )
    from qdash.sdk._runs import Executions
    from qdash.sdk.calibration_spec import CalibrationSpecTargets


class CalibrationRun(Run):
    """A dispatched calibration, returned by :meth:`Chip.calibrate`.

    ``execution_id`` is the execution the server created for the first step; ``response`` is
    the dispatch response as the API returned it. :meth:`get` and :meth:`wait` return a
    :class:`~qdash.sdk.RunResult` for the whole calibration: a failed or cancelled one is
    returned, not raised, and a timeout leaves it running.
    """

    def __init__(self, executions: Executions, response: ExecuteCalibrationRunResponse) -> None:
        super().__init__(executions, response.execution_id)
        self.response = response

    @override
    def _progress_label(self) -> str:
        return f"calibration run {self.execution_id}"


class Chip:
    """Calibration on one chip, reached as ``QDash.chip(chip_id)``.

    Holds the session's client, project and the chip ID; creating it sends no request.
    """

    def __init__(
        self, calibration_runs: CalibrationRuns, executions: Executions, chip_id: str
    ) -> None:
        if not isinstance(chip_id, str) or not chip_id:
            raise ValueError("chip_id must be a non-empty string")
        self._calibration_runs = calibration_runs
        self._executions = executions
        self._chip_id = chip_id

    @property
    def chip_id(self) -> str:
        return self._chip_id

    @override
    def __repr__(self) -> str:
        return f"Chip({self._chip_id!r})"

    @overload
    def validate_calibration(
        self, spec: CalibrationSpec, /, *, backend_name: str | None = None
    ) -> ValidateCalibrationSpecResponse: ...

    @overload
    def validate_calibration(
        self,
        targets: CalibrationSpecTargets | CalibrationTargets | Mapping[str, Any],
        steps: Sequence[BaseModel | Mapping[str, Any]],
        *,
        name: str | None = None,
        default_run_parameters: Mapping[str, Any] | None = None,
        tags: Sequence[str] | None = None,
        backend_name: str | None = None,
    ) -> ValidateCalibrationSpecResponse: ...

    def validate_calibration(
        self,
        targets: CalibrationSpec | CalibrationSpecTargets | CalibrationTargets | Mapping[str, Any],
        steps: Sequence[BaseModel | Mapping[str, Any]] | None = None,
        *,
        name: str | None = None,
        default_run_parameters: Mapping[str, Any] | None = None,
        tags: Sequence[str] | None = None,
        backend_name: str | None = None,
    ) -> ValidateCalibrationSpecResponse:
        """Check a calibration on this chip without running it.

        Takes the same arguments as :meth:`calibrate`. The server reports every problem,
        including preflight checks that read calibration data, in the response; ``valid`` is
        false when there is any. Nothing is dispatched.
        """
        spec = _calibration_spec(targets, steps, name, default_run_parameters, tags)
        return self._calibration_runs.validate(
            spec, chip_id=self._chip_id, backend_name=backend_name
        )

    @overload
    def calibrate(
        self, spec: CalibrationSpec, /, *, backend_name: str | None = None
    ) -> CalibrationRun: ...

    @overload
    def calibrate(
        self,
        targets: CalibrationSpecTargets | CalibrationTargets | Mapping[str, Any],
        steps: Sequence[BaseModel | Mapping[str, Any]],
        *,
        name: str | None = None,
        default_run_parameters: Mapping[str, Any] | None = None,
        tags: Sequence[str] | None = None,
        backend_name: str | None = None,
    ) -> CalibrationRun: ...

    def calibrate(
        self,
        targets: CalibrationSpec | CalibrationSpecTargets | CalibrationTargets | Mapping[str, Any],
        steps: Sequence[BaseModel | Mapping[str, Any]] | None = None,
        *,
        name: str | None = None,
        default_run_parameters: Mapping[str, Any] | None = None,
        tags: Sequence[str] | None = None,
        backend_name: str | None = None,
    ) -> CalibrationRun:
        """Start a calibration on this chip: a whole ``CalibrationSpec``, or ``targets`` and ``steps``.

        ``chip.calibrate(spec)`` sends the :class:`~qdash.sdk.calibration_spec.CalibrationSpec` (or any
        ``CalibrationSpec``) as it is, with every field that was set. It takes only
        ``backend_name`` besides; ``steps``, ``name``, ``default_run_parameters`` or ``tags``
        with it raise ``TypeError``, so set them on the spec instead.

        ``chip.calibrate(targets, steps, ...)`` builds the spec: ``steps`` run in order on
        ``targets``, ``name`` is the execution's display name, ``default_run_parameters`` the
        run parameters every task call starts from, and ``tags`` the execution's tags; the
        server's defaults apply to any left out.

        Dispatches one calibration run, which measures on the hardware. The
        request is sent once. The server validates the calibration before dispatch and
        rejects one with problems with ``QDashValidationError``; calling
        :meth:`validate_calibration` first is optional. Requires a project on the session.
        Returns once the run is dispatched; call :meth:`CalibrationRun.wait` to follow it.
        """
        spec = _calibration_spec(targets, steps, name, default_run_parameters, tags)
        run = self._calibration_runs.execute(spec, chip_id=self._chip_id, backend_name=backend_name)
        return CalibrationRun(self._executions, run.response)


def _calibration_spec(
    targets: CalibrationSpec | CalibrationSpecTargets | CalibrationTargets | Mapping[str, Any],
    steps: Sequence[BaseModel | Mapping[str, Any]] | None,
    name: str | None,
    default_run_parameters: Mapping[str, Any] | None,
    tags: Sequence[str] | None,
) -> CalibrationSpec:
    if isinstance(targets, CalibrationSpec):
        # A whole spec is sent as it is; a field given beside it would have to override
        # or be dropped, so the call is rejected before any request.
        extra = [
            label
            for label, value in (
                ("steps", steps),
                ("name", name),
                ("default_run_parameters", default_run_parameters),
                ("tags", tags),
            )
            if value is not None
        ]
        if extra:
            raise TypeError(
                f"a CalibrationSpec already defines {', '.join(extra)}; set them on the CalibrationSpec "
                "instead of passing them with it"
            )
        return targets
    if steps is None:
        raise TypeError("steps is required with targets; or pass a whole CalibrationSpec")
    # Only the options given are set, so the spec leaves the rest to the server's defaults.
    options: dict[str, Any] = {}
    if name is not None:
        options["name"] = name
    if default_run_parameters is not None:
        options["default_run_parameters"] = default_run_parameters
    if tags is not None:
        options["tags"] = tags
    return CalibrationSpec(targets=targets, steps=steps, **options)
