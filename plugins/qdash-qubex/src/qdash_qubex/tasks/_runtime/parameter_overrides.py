"""Temporarily apply task-level control parameter overrides to a Qubex session."""

import logging
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from typing import Any

from qdash.plugin_sdk import run_logger
from qdash_qubex.tasks._runtime.frequency_settings import (
    backend_settings_for_frequency,
)
from qdash_qubex.tasks._runtime.quel3_workarounds import managed_modified_frequencies

logger = logging.getLogger(__name__)

_OVERRIDE_TOLERANCE = 1e-9


@contextmanager
def overridden_control_params(
    exp: Any,
    label: str,
    *,
    readout_amplitude: float | None,
    control_amplitude: float | None,
    control_frequency: float | None,
) -> Generator[None, None, None]:
    """Apply amplitude and control frequency overrides, restoring amplitudes on exit.

    Amplitudes are only written when they differ from the Qubex default. A
    ``None`` value leaves that parameter untouched.
    """
    amplitude_overrides = {
        "readout_amplitude": readout_amplitude,
        "control_amplitude": control_amplitude,
    }
    original_values: dict[str, Any] = {}
    try:
        for name, override_value in amplitude_overrides.items():
            if override_value is None:
                continue
            control_params = exp.experiment_system.control_params
            default_value = getattr(control_params, f"get_{name}")(label)
            if abs(override_value - default_value) > _OVERRIDE_TOLERANCE:
                values_by_label = getattr(exp.params, name)
                original_values[name] = values_by_label[label]
                values_by_label[label] = override_value

        if control_frequency is not None:
            with managed_modified_frequencies(
                exp, {label: control_frequency}, context=f"a control frequency override of {label}"
            ):
                yield
        else:
            yield
    finally:
        for name, original_value in original_values.items():
            getattr(exp.params, name)[label] = original_value


@contextmanager
def modified_qubit_readout_frequencies(
    exp: Any,
    *,
    qubit_label: str,
    frequency_overrides: dict[str, float],
    resonator_label: str | None = None,
) -> Generator[None, None, None]:
    """Apply Qubex backend settings and logical frequency overrides together.

    ``modified_frequencies`` updates the experiment model, but Qblox/Quel1
    backend LO/CNCO settings also need to follow explicit spectroscopy and
    chevron frequency overrides. Unit-test dummy experiments do not expose
    ``ctx``/``system_manager``, so they fall back to ``modified_frequencies`` only.
    """
    with ExitStack() as stack:
        if hasattr(exp, "ctx") and hasattr(exp, "system_manager"):
            for target_label, frequency in frequency_overrides.items():
                backend_settings = backend_settings_for_frequency(
                    exp,
                    qubit_label=qubit_label,
                    resonator_label=resonator_label,
                    target_label=target_label,
                    frequency=float(frequency),
                )
                run_logger(logger).info(f"[backend_settings] {backend_settings}")
                stack.enter_context(
                    exp.system_manager.modified_backend_settings(**backend_settings)
                )

        stack.enter_context(
            managed_modified_frequencies(
                exp, frequency_overrides, context=f"frequency overrides of {qubit_label}"
            )
        )
        yield
