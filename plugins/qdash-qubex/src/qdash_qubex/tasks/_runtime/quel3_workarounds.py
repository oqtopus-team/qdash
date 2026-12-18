"""Temporary QuEL-3-specific workarounds for upstream Qubex limitations.

Everything here is a stopgap for behavior Qubex does not yet handle on QuEL-3.
Delete this module, and its call sites, once the upstream fixes land.
"""

import logging
from collections.abc import Generator, Sequence
from contextlib import ExitStack, contextmanager
from typing import Any

from qdash.plugin_sdk import run_logger

logger = logging.getLogger(__name__)


# Qubex raises this when a QuEL-3 trigger may or may not have run; matched by
# name so the plugin needs no QuEL-3 import on other backends.
_OUTCOME_UNKNOWN_NAME = "Quel3ExecutionOutcomeUnknown"


class Quel3HardwareStateError(RuntimeError):
    """The QuEL-3 hardware was left in an unknown state.

    Later measurements on it cannot be trusted, so callers must abort instead of
    treating this as a per-qubit failure. ``abort_batch_retry`` tells QDash not to
    retry the batch MUX by MUX and to stop driving the hardware.
    """

    abort_batch_retry = True


class Quel3PortRestoreError(Quel3HardwareStateError):
    """Restoring a QuEL-3 port's instruments or sweep configuration failed.

    The port is left in an unknown deployment; see ``Quel3HardwareStateError``.
    """


def _linked_errors(error: BaseException) -> list[BaseException]:
    """``error``, the errors it was raised from or during, and group members."""
    seen: set[int] = set()
    pending = [error]
    found: list[BaseException] = []
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        found.append(current)
        pending.extend(
            linked for linked in (current.__cause__, current.__context__) if linked is not None
        )
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
    return found


def is_quel3_outcome_unknown(error: BaseException) -> bool:
    """Whether Qubex reported that a QuEL-3 execution may or may not have run."""
    return any(
        cls.__name__ == _OUTCOME_UNKNOWN_NAME
        for linked in _linked_errors(error)
        for cls in type(linked).__mro__
    )


def aborts_hardware_use(error: BaseException) -> bool:
    """Whether ``error`` left the hardware state unknown, so no retry may drive it."""
    return is_quel3_outcome_unknown(error) or any(
        getattr(linked, "abort_batch_retry", False) is True for linked in _linked_errors(error)
    )


@contextmanager
def guard_quel3_execution(context: str) -> Generator[None, None, None]:
    """Turn a QuEL-3 execution of unknown outcome into ``Quel3HardwareStateError``.

    Qubex's ``Quel3ExecutionOutcomeUnknown`` means a trigger may have fired, so
    the hardware state is unknown; as an ordinary error a batch would retry or
    skip past it. Every other error, and every interrupt, passes unchanged.
    """
    try:
        yield
    except Quel3HardwareStateError:
        raise
    except Exception as error:
        if not is_quel3_outcome_unknown(error):
            raise
        raise Quel3HardwareStateError(
            f"QuEL-3 execution outcome unknown during {context}: {error}"
        ) from error


@contextmanager
def managed_sweep_configuration(
    system_manager: Any, configuration: Any, *, context: str = "a frequency sweep"
) -> Generator[None, None, None]:
    """Enter Qubex ``modified_sweep_configuration``; a failed restore aborts the caller.

    Qubex restores the previous instrument configuration on exit and raises
    (for example ``RuntimeError("Could not restore instrument configuration.")``)
    when it cannot. The port is then in an unknown deployment, so that failure
    becomes ``Quel3PortRestoreError``, carrying any error of the body. An interrupt
    (``KeyboardInterrupt``, cancellation) stays the error raised.
    """
    manager = system_manager.modified_sweep_configuration(configuration)
    manager.__enter__()
    try:
        yield
    except BaseException as body_error:
        try:
            suppressed = manager.__exit__(type(body_error), body_error, body_error.__traceback__)
        except BaseException as restore_error:
            if restore_error is body_error:
                raise
            _raise_restore_failure(restore_error, body_error, context)
            raise
        if not suppressed:
            raise
        return
    try:
        manager.__exit__(None, None, None)
    except BaseException as restore_error:
        _raise_restore_failure(restore_error, None, context)
        raise


def _raise_restore_failure(
    restore_error: BaseException, body_error: BaseException | None, context: str
) -> None:
    """Raise the error a failed sweep-configuration restore should surface.

    Returns only when ``restore_error`` itself should propagate.
    """
    if not isinstance(restore_error, Exception) or isinstance(
        restore_error, Quel3HardwareStateError
    ):
        return
    if body_error is not None and not isinstance(body_error, Exception):
        raise body_error
    logger.error("Failed to restore the sweep configuration after %s", context)
    detail = "" if body_error is None else f" (sweep error: {body_error})"
    raise Quel3PortRestoreError(
        f"Failed to restore the QuEL-3 sweep configuration after {context}: {restore_error}{detail}"
    ) from restore_error


@contextmanager
def quel3_sweep_port_workaround(exp: Any, target_label: str) -> Generator[None, None, None]:
    """Deploy only ``target_label`` on its QuEL-3 port during a frequency sweep.

    Qubex ``Quel3FrequencyConfigurationManager.modified()`` redeploys the swept
    target with a fixed sweep width (1.8 GHz on ``tx_`` ports, 0.8 GHz on
    ``trx_`` ports) using ``append=True``. The co-resident targets that
    ``ConfigureAll`` deployed on the same port (``-ef``, ``-fh``, ``-CR``,
    readout siblings) stay deployed, and quelware rejects the deployment with
    ``Ranges exceed single stream bandwidth and grid constraints, and no second
    stream is available.`` Deploying only the target before the sweep and
    redeploying the cached port configuration afterwards avoids that.
    Non-QuEL-3 backends and dummy test experiments are left untouched.

    Temporary QDash-side workaround: remove this module and its call sites in
    ``check_qubit_spectroscopy.py``, ``check_resonator_qubit_mapping.py`` and
    ``check_resonator_spectroscopy.py`` once Qubex isolates and restores the
    swept target's port in ``Quel3FrequencyConfigurationManager``.
    """
    if not hasattr(exp, "system_manager") or exp.system_manager.backend_kind != "quel3":
        yield
        return

    controller = exp.system_manager.backend_controller
    config = controller.get_instrument_configuration()
    target_spec = next((s for s in config.instruments if s.alias == target_label), None)
    if target_spec is None:
        yield
        return
    port_specs = tuple(s for s in config.instruments if s.port_id == target_spec.port_id)
    if len(port_specs) <= 1:
        yield
        return

    from qubex.backend.quel3.models import InstrumentConfiguration

    run_logger(logger).info(
        "[quel3] isolating %s on %s (co-resident: %s)",
        target_label,
        target_spec.port_id,
        [s.alias for s in port_specs if s is not target_spec],
    )

    def restore(body_error: BaseException | None) -> None:
        try:
            controller.deploy_instruments(
                configuration=InstrumentConfiguration(instruments=port_specs), append=False
            )
        except Exception as restore_error:
            logger.exception(
                "Failed to restore QuEL-3 port %s instruments after isolating %s",
                target_spec.port_id,
                target_label,
            )
            # An interrupt (KeyboardInterrupt, cancellation) stays the error raised. Any
            # other failure is replaced: an unrestored port must abort the caller, not
            # read as an ordinary sweep error a batch would skip past.
            if isinstance(body_error, Exception) or body_error is None:
                detail = "" if body_error is None else f" (sweep error: {body_error})"
                raise Quel3PortRestoreError(
                    f"Failed to restore QuEL-3 port {target_spec.port_id} instruments "
                    f"after isolating {target_label}: {restore_error}{detail}"
                ) from restore_error

    try:
        # A failed isolation can leave the port partially deployed, so it also restores.
        controller.deploy_instruments(
            configuration=InstrumentConfiguration(instruments=(target_spec,)), append=False
        )
        yield
    except BaseException as error:
        restore(error)
        raise
    restore(None)


@contextmanager
def quel3_sweep_ports_workaround(
    exp: Any, target_labels: Sequence[str]
) -> Generator[None, None, None]:
    """Apply ``quel3_sweep_port_workaround`` to several targets swept together.

    The targets must sit on distinct ports; the multiplexed CW scans that use
    this scan qubits sharing a control port one at a time. Restores in reverse
    order. Remove together with ``quel3_sweep_port_workaround``.
    """
    with ExitStack() as stack:
        for label in target_labels:
            stack.enter_context(quel3_sweep_port_workaround(exp, label))
        yield
