"""QDash Workflow - run calibrations inside a saved workflow.

Public API:
    CalibrationSession: The launch's calibration session; ``run()`` executes steps
    calibration_flow: Prefect ``@flow`` with QDash's terminal hooks and a session name
    resolve_calib_context: Check the user, chip, project and backend of a run
    CalibrationResult, CalibrationValidation: What ``run()`` and ``validate()`` return
    TaskCall: One call of a task inside a step (the worker's validated subclass of
        ``qdash.calibration.TaskCall``)
    sweep: Declarative sweep values for run parameters

Targets and steps come from :mod:`qdash.calibration`, the definitions the SDK sends too.

Example:
    ```python
    from qdash.calibration import OneQubit, QubitTargets, TaskCall
    from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context


    @calibration_flow(session_name="Rabi and pulses")
    def my_calibration(username, chip_id, qids, flow_name=None, project_id=None):
        context = resolve_calib_context(username, chip_id, project_id=project_id)
        session = CalibrationSession.from_context(context)
        return session.run(
            targets=QubitTargets(qids),
            steps=[
                OneQubit(
                    step_id="rabi_and_pulse",
                    tasks=[TaskCall(name="CheckRabi"), TaskCall(name="CreateHPIPulse")],
                )
            ],
        )
    ```
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from qdash.calibration import CalibrationResult, CalibrationValidation
    from qdash.datamodel.task_call import TaskCall
    from qdash.workflow import sweep
    from qdash.workflow.service import (
        CalibContext,
        CalibContextError,
        CalibrationSession,
        ConfigFileType,
        GitHubIntegration,
        GitHubPushConfig,
        calibration_flow,
        generate_execution_id,
        resolve_calib_context,
    )

__all__ = [
    "CalibContext",
    "CalibContextError",
    "CalibrationResult",
    "CalibrationSession",
    "CalibrationValidation",
    "ConfigFileType",
    "GitHubIntegration",
    "GitHubPushConfig",
    "TaskCall",
    "calibration_flow",
    "generate_execution_id",
    "resolve_calib_context",
    "sweep",
]

# Imported on first use (PEP 562), so importing a subpackage such as the pure scheduling
# core (``qdash.workflow.core``) loads neither Prefect nor the service layer.
_EXPORTS: dict[str, tuple[str, str | None]] = {
    "CalibrationResult": ("qdash.calibration", "CalibrationResult"),
    "CalibrationValidation": ("qdash.calibration", "CalibrationValidation"),
    "TaskCall": ("qdash.datamodel.task_call", "TaskCall"),
    "sweep": ("qdash.workflow.sweep", None),
    **{
        name: ("qdash.workflow.service", name)
        for name in (
            "CalibContext",
            "CalibContextError",
            "CalibrationSession",
            "ConfigFileType",
            "GitHubIntegration",
            "GitHubPushConfig",
            "calibration_flow",
            "generate_execution_id",
            "resolve_calib_context",
        )
    },
}


def __getattr__(name: str) -> Any:
    """Import a public name of the package on first use, and keep it."""
    try:
        module_name, attribute = _EXPORTS[name]
    except KeyError:
        msg = f"module {__name__!r} has no attribute {name!r}"
        raise AttributeError(msg) from None
    module = importlib.import_module(module_name)
    value = module if attribute is None else getattr(module, attribute)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
