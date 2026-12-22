"""Temporarily apply task-level control parameter overrides to a Qubex session."""

import logging
from collections.abc import Callable, Generator, Mapping, MutableMapping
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
def restored_entries(
    get_store: Callable[[], MutableMapping[str, Any]], values: Mapping[str, Any]
) -> Generator[None, None, None]:
    """Write ``values`` into the store ``get_store()`` returns and restore it on exit.

    A label that was absent before is removed again, so the session does not keep
    an entry it never had. The entries are restored on normal exit and on error.
    The store is looked up again on exit because Qubex helpers may replace the
    whole per-label dictionary while they run.
    """
    store = get_store()
    originals = {label: (label in store, store.get(label)) for label in values}
    try:
        for label, value in values.items():
            store[label] = value
        yield
    finally:
        store = get_store()
        for label, (present, original) in originals.items():
            if present:
                store[label] = original
            else:
                store.pop(label, None)


@contextmanager
def session_parameter_overrides(
    exp: Any,
    *,
    readout_amplitude: Mapping[str, float] | None = None,
    control_amplitude: Mapping[str, float] | None = None,
    frequencies: Mapping[str, float] | None = None,
    context: str = "task frequency overrides",
) -> Generator[None, None, None]:
    """Apply per-label Qubex amplitudes and frequencies for one block, then restore them.

    ``readout_amplitude`` and ``control_amplitude`` are written into
    ``exp.params``; ``frequencies`` go through Qubex ``modified_frequencies``.
    Every change is undone on exit, also when the block raises, so a task never
    leaks its session parameters into the next task of the same Qubex session.
    """
    with ExitStack() as stack:
        for name, values in (
            ("readout_amplitude", readout_amplitude),
            ("control_amplitude", control_amplitude),
        ):
            if values is not None and len(values) > 0:
                stack.enter_context(
                    restored_entries(
                        lambda name=name: getattr(exp.params, name),
                        {label: float(value) for label, value in values.items()},
                    )
                )
        if frequencies is not None and len(frequencies) > 0:
            stack.enter_context(managed_modified_frequencies(exp, frequencies, context=context))
        yield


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
    control_params = exp.experiment_system.control_params
    amplitudes: dict[str, dict[str, float]] = {}
    for name, override_value in (
        ("readout_amplitude", readout_amplitude),
        ("control_amplitude", control_amplitude),
    ):
        if override_value is None:
            continue
        default_value = getattr(control_params, f"get_{name}")(label)
        if abs(override_value - default_value) > _OVERRIDE_TOLERANCE:
            amplitudes[name] = {label: override_value}
    with session_parameter_overrides(
        exp,
        readout_amplitude=amplitudes.get("readout_amplitude"),
        control_amplitude=amplitudes.get("control_amplitude"),
        frequencies=None if control_frequency is None else {label: control_frequency},
        context=f"a control frequency override of {label}",
    ):
        yield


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
