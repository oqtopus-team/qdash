"""TaskResultProcessor for validating and processing task results.

This module provides the TaskResultProcessor class that handles
validation of task outputs, R² checks, and fidelity validation.
"""

import logging
import math
import numbers
from collections.abc import Mapping
from typing import Any, TypeVar

from qdash.plugin_sdk import ParameterModel

logger = logging.getLogger(__name__)

ParameterT = TypeVar("ParameterT", bound=ParameterModel)


class TaskResultProcessingError(Exception):
    """Exception raised when task result processing fails."""


class R2ValidationError(TaskResultProcessingError):
    """Exception raised when R² validation fails."""


class FidelityValidationError(TaskResultProcessingError):
    """Exception raised when fidelity validation fails."""


class OutputValueValidationError(TaskResultProcessingError):
    """Exception raised when an output value or uncertainty is not a finite number."""


def is_invalid_measurement(value: object) -> bool:
    """Whether ``value`` cannot be stored as a measurement; ``None`` (missing) passes.

    A finite real number passes. A bool, NumPy bool, NaN, infinity, string (even ``"5.25"``,
    since a validated model never holds one), or any other object does not; such a value
    reaches here only by mutating or copying a model without validation.
    """
    if value is None:
        return False
    if isinstance(value, bool) or getattr(getattr(value, "dtype", None), "kind", None) == "b":
        return True
    if not isinstance(value, numbers.Real):
        return True
    if isinstance(value, numbers.Integral):
        return False
    return not math.isfinite(value)


class TaskResultProcessor:
    """Processor for validating and processing task results.

    This class handles:
    - R² validation against thresholds
    - Fidelity validation for RB tasks
    - Output parameter filtering on validation failure

    """

    def __init__(self, r2_threshold: float = 0.7) -> None:
        """Initialize TaskResultProcessor.

        Parameters
        ----------
        r2_threshold : float
            Default R² threshold for validation

        """
        self.r2_threshold = r2_threshold

    def validate_r2(
        self,
        r2: Mapping[str, float | None] | None,
        qid: str,
        threshold: float | None = None,
    ) -> bool:
        """Validate R² value against threshold.

        Parameters
        ----------
        r2 : Mapping[str, float | None] | None
            Mapping from qid to R² values
        qid : str
            The qubit ID to check
        threshold : float | None
            Optional custom threshold (uses default if None)

        Returns
        -------
        bool
            True if R² is valid (above threshold), False otherwise

        Raises
        ------
        R2ValidationError
            If R² is below threshold

        """
        if r2 is None:
            return True

        if qid not in r2:
            return True

        r2_value = r2[qid]
        if r2_value is None:
            return True

        check_threshold = threshold if threshold is not None else self.r2_threshold

        # A NaN would pass ``<=`` and be accepted as a good fit.
        if is_invalid_measurement(r2_value):
            raise R2ValidationError(f"R² value is not finite for qid {qid}: {r2_value}")
        if r2_value <= check_threshold:
            raise R2ValidationError(
                f"R² value too low for qid {qid}: {r2_value:.4f} <= {check_threshold}"
            )

        return True

    def validate_fidelity(
        self,
        output_parameters: Mapping[str, ParameterModel],
        task_name: str,
    ) -> bool:
        """Validate fidelity parameters (finite and within ``0.0 <= value <= 1.0``).

        Validates all output parameters whose name contains 'fidelity'.
        A fidelity below 0%, above 100%, or not a finite number indicates a
        measurement or calculation error and should cause the task to fail.

        Parameters
        ----------
        output_parameters : dict[str, ParameterModel]
            The output parameters from the task
        task_name : str
            The name of the task

        Returns
        -------
        bool
            True if all fidelity parameters are valid

        Raises
        ------
        FidelityValidationError
            If any fidelity parameter is not finite or lies outside 0%..100%

        """
        for param_name, param in output_parameters.items():
            if "fidelity" not in param_name.lower():
                continue

            if param.value is None:
                continue

            if is_invalid_measurement(param.value):
                raise FidelityValidationError(
                    f"Fidelity is not finite for {task_name}.{param_name}: {param.value}"
                )
            if param.value < 0.0:
                raise FidelityValidationError(
                    f"Fidelity is negative for {task_name}.{param_name}: {param.value * 100:.2f}%"
                )
            if param.value > 1.0:
                raise FidelityValidationError(
                    f"Fidelity exceeds 100% for {task_name}.{param_name}: {param.value * 100:.2f}%"
                )

        return True

    def validate_output_values(
        self,
        output_parameters: Mapping[str, ParameterModel],
        task_name: str,
    ) -> bool:
        """Validate that every output value and uncertainty is finite or missing.

        ``None`` means missing and ``0``/``0.0`` is a valid measurement; a bool, NaN, or
        infinity is never stored as a calibration value.

        Raises
        ------
        OutputValueValidationError
            If a ``value`` or ``error`` is a bool or a non-finite number

        """
        for param_name, param in output_parameters.items():
            for field_name, value in (("value", param.value), ("error", param.error)):
                if is_invalid_measurement(value):
                    raise OutputValueValidationError(
                        f"Output {field_name} is not a finite number for "
                        f"{task_name}.{param_name}: {value!r}"
                    )
        return True

    def get_output_parameter_names(self, output_parameters: dict[str, ParameterModel]) -> list[str]:
        """Get list of output parameter names.

        Parameters
        ----------
        output_parameters : dict[str, ParameterModel]
            The output parameters

        Returns
        -------
        list[str]
            List of parameter names

        """
        return list(output_parameters.keys())

    def filter_output_parameters_on_r2_failure(
        self,
        output_parameters: dict[str, ParameterT],
    ) -> dict[str, ParameterT]:
        """Filter out output parameters when R² validation fails.

        This is called when R² is too low - we don't want to save
        the unreliable calibration values.

        Parameters
        ----------
        output_parameters : dict[str, ParameterModel]
            The output parameters to filter

        Returns
        -------
        dict[str, ParameterModel]
            Empty dict (all parameters filtered out)

        """
        logger.warning("Filtering out %s output parameters due to low R²", len(output_parameters))
        return {}

    def process_run_result(
        self,
        raw_result: Any,
        r2: dict[str, float] | None,
        qid: str,
        task_name: str,
        r2_threshold: float | None = None,
    ) -> dict[str, Any]:
        """Process a run result, validating R² values.

        Parameters
        ----------
        raw_result : Any
            The raw result from the task run
        r2 : dict[str, float] | None
            R² values per qid
        qid : str
            The qubit ID
        task_name : str
            The task name
        r2_threshold : float | None
            Custom R² threshold

        Returns
        -------
        dict[str, Any]
            Dictionary with processed result info

        Raises
        ------
        R2ValidationError
            If R² validation fails

        """
        result = {
            "raw_result": raw_result,
            "r2": r2,
            "r2_valid": True,
        }

        if r2 is not None and qid in r2:
            try:
                self.validate_r2(r2, qid, r2_threshold)
            except R2ValidationError:
                result["r2_valid"] = False
                raise

        return result

    def process_output_parameters(
        self,
        output_parameters: dict[str, ParameterT],
        task_name: str,
        execution_id: str,
        task_id: str,
    ) -> dict[str, ParameterT]:
        """Process output parameters, validating and attaching metadata.

        Parameters
        ----------
        output_parameters : dict[str, ParameterModel]
            The output parameters to process
        task_name : str
            The task name
        execution_id : str
            The execution ID to attach
        task_id : str
            The task ID to attach

        Returns
        -------
        dict[str, ParameterModel]
            Processed output parameters

        Raises
        ------
        OutputValueValidationError
            If an output value or uncertainty is not finite
        FidelityValidationError
            If fidelity validation fails

        """
        self.validate_output_values(output_parameters, task_name)
        # Validate fidelity for RB tasks
        self.validate_fidelity(output_parameters, task_name)

        # Attach execution_id and task_id to output parameters
        for param in output_parameters.values():
            param.execution_id = execution_id
            param.task_id = task_id

        return output_parameters
