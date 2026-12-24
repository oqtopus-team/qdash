"""Temporary QuEL-3-specific workarounds for upstream Qubex limitations.

Everything here is a stopgap for behavior Qubex does not yet handle on QuEL-3.
Delete this module, and its call sites, once the upstream fixes land.
"""

import logging
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager
from types import SimpleNamespace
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


def linked_errors(error: BaseException) -> list[BaseException]:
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
        for linked in linked_errors(error)
        for cls in type(linked).__mro__
    )


def aborts_hardware_use(error: BaseException) -> bool:
    """Whether ``error`` left the hardware state unknown, so no retry may drive it."""
    return is_quel3_outcome_unknown(error) or any(
        getattr(linked, "abort_batch_retry", False) is True for linked in linked_errors(error)
    )


@contextmanager
def guard_quel3_execution(context: str, owner: Any = None) -> Generator[None, None, None]:
    """Turn errors that leave the QuEL-3 hardware state unknown into ``Quel3HardwareStateError``.

    Qubex's ``Quel3ExecutionOutcomeUnknown`` means a trigger may have fired, so
    the hardware state is unknown; it becomes ``Quel3HardwareStateError``. A
    restore Qubex attempted itself and could not finish leaves an unknown
    deployment; it becomes ``Quel3PortRestoreError``. Qubex reports some such
    failures as ``Could not restore ...`` (for example from the sweep
    configuration ``measure_electrical_delay`` applies), but a routine that
    changes frequencies internally redeploys their instruments on exit and lets
    the controller's error, of any type and message, escape. So, given ``owner``
    (a Qubex ``Experiment`` or its context), a failure after which the QuEL-3
    controller no longer holds an instrument alias it held before is also a
    failed restore. As ordinary errors a batch would retry or skip past them.
    Every other error, and every interrupt, passes unchanged.
    """
    before = _deployed_aliases(owner)
    try:
        yield
    except Quel3HardwareStateError:
        raise
    except Exception as error:
        if is_quel3_outcome_unknown(error):
            raise Quel3HardwareStateError(
                f"QuEL-3 execution outcome unknown during {context}: {error}"
            ) from error
        lost = _lost_aliases(owner, before)
        if _rollback_failed(error) or lost:
            logger.exception(
                "Qubex could not restore the hardware configuration during %s", context
            )
            detail = f" (instruments no longer deployed: {sorted(lost)})" if lost else ""
            raise Quel3PortRestoreError(
                f"Qubex could not restore the hardware configuration during {context}: "
                f"{error}{detail}"
            ) from error
        raise


# Qubex's message when it cannot roll an instrument or frequency change back
# (``Could not restore instrument configuration.`` on QuEL-3, ``... frequency
# configuration.`` on QuEL-1).
_ROLLBACK_FAILED_TEXT = "Could not restore"


def _rollback_failed(error: BaseException) -> bool:
    """Whether Qubex reported, anywhere in ``error``, a restore it could not finish."""
    return any(_ROLLBACK_FAILED_TEXT in str(linked) for linked in linked_errors(error))


def _instrument_snapshot(owner: Any) -> tuple[Any, ...] | None:
    """The deployed QuEL-3 instruments of ``owner``'s system manager, or None.

    ``owner`` is a Qubex ``Experiment`` or its context; other backends and test
    doubles without a QuEL-3 controller give None.
    """
    system_manager = getattr(owner, "system_manager", None)
    if system_manager is None or getattr(system_manager, "backend_kind", None) != "quel3":
        return None
    try:
        return tuple(system_manager.backend_controller.get_instrument_configuration().instruments)
    except Exception:  # a probe; the change itself reports controller failures
        return None


def _deployed_aliases(owner: Any) -> frozenset[str] | None:
    """The aliases of the instruments ``owner``'s QuEL-3 controller holds, or None."""
    if owner is None:
        return None
    instruments = _instrument_snapshot(owner)
    if instruments is None:
        return None
    return frozenset(str(instrument.alias) for instrument in instruments)


def _lost_aliases(owner: Any, before: frozenset[str] | None) -> frozenset[str]:
    """The aliases deployed in ``before`` that ``owner``'s controller no longer holds.

    A controller that cannot be read afterwards counts as having lost them all.
    """
    if before is None or not before:
        return frozenset()
    after = _deployed_aliases(owner)
    return before if after is None else before - after


def _raise_failed_rollback(
    error: Exception, owner: Any, before: tuple[Any, ...] | None, context: str
) -> None:
    """Raise ``Quel3PortRestoreError`` when a failed change was not rolled back.

    Qubex rolls a failed instrument or frequency change back before raising. It
    either says the rollback failed, or the controller no longer holds an
    instrument it held before; the hardware is then in an unknown deployment.
    Returns when the rollback succeeded, so ``error`` stays an ordinary failure.
    """
    if isinstance(error, Quel3HardwareStateError):
        return
    failed = _rollback_failed(error)
    if not failed and before is not None:
        after = _instrument_snapshot(owner)
        failed = after is not None and any(instrument not in after for instrument in before)
    if not failed:
        return
    logger.error("Failed to roll back the hardware configuration for %s", context)
    raise Quel3PortRestoreError(
        f"Could not roll back the hardware configuration after a failed change for "
        f"{context}: {error}"
    ) from error


@contextmanager
def _restoring(
    enter: Callable[[], AbstractContextManager[Any]], owner: Any, context: str
) -> Generator[None, None, None]:
    """Enter the Qubex context manager ``enter()`` returns; a failed restore aborts.

    A failed entry whose rollback failed, and any failure of the restore on exit,
    become ``Quel3PortRestoreError`` (see :func:`managed_sweep_configuration`).
    """
    before = _instrument_snapshot(owner)
    manager = enter()
    try:
        manager.__enter__()
    except Exception as error:
        _raise_failed_rollback(error, owner, before, context)
        raise
    try:
        yield
    except Exception as body_error:
        try:
            suppressed = manager.__exit__(type(body_error), body_error, body_error.__traceback__)
        except BaseException as restore_error:
            if restore_error is body_error:
                raise
            _raise_restore_failure(restore_error, body_error, context)
            raise
        if not bool(suppressed):
            raise
        return
    except BaseException as body_error:
        # An interrupt (KeyboardInterrupt, cancellation) stays the error raised even
        # when Qubex's restore would suppress it.
        try:
            manager.__exit__(type(body_error), body_error, body_error.__traceback__)
        except BaseException as restore_error:
            if restore_error is body_error:
                raise
            _raise_restore_failure(restore_error, body_error, context)
            raise
        raise
    try:
        manager.__exit__(None, None, None)
    except BaseException as restore_error:
        _raise_restore_failure(restore_error, None, context)
        raise


@contextmanager
def managed_sweep_configuration(
    system_manager: Any, configuration: Any, *, context: str = "a frequency sweep"
) -> Generator[None, None, None]:
    """Enter Qubex ``modified_sweep_configuration``; a failed restore aborts the caller.

    Qubex restores the previous instrument configuration on exit and raises
    (for example ``RuntimeError("Could not restore instrument configuration.")``)
    when it cannot. It also rolls back a deployment that fails on entry, and that
    rollback can fail the same way. The port is then in an unknown deployment, so
    either failure becomes ``Quel3PortRestoreError``, carrying any error of the
    body. An interrupt (``KeyboardInterrupt``, cancellation) stays the error raised.
    """
    with _restoring(
        lambda: system_manager.modified_sweep_configuration(configuration),
        SimpleNamespace(system_manager=system_manager),
        context,
    ):
        yield


@contextmanager
def managed_modified_frequencies(
    owner: Any, frequencies: Mapping[str, float], *, context: str = "a frequency change"
) -> Generator[None, None, None]:
    """Enter ``owner.modified_frequencies(frequencies)``; a failed restore aborts the caller.

    ``owner`` is a Qubex ``Experiment`` or its context. Qubex redeploys the
    changed QuEL-3 instruments (and QuEL-1 frequency settings) on exit; when that
    restore fails, or a failed entry is not rolled back, the hardware keeps an
    unknown configuration, so the failure becomes ``Quel3PortRestoreError``
    exactly as in :func:`managed_sweep_configuration`.
    """
    with _restoring(lambda: owner.modified_frequencies(dict(frequencies)), owner, context):
        yield


def _raise_restore_failure(
    restore_error: BaseException, body_error: BaseException | None, context: str
) -> None:
    """Raise the error a failed restore of a temporary hardware change should surface.

    Returns only when ``restore_error`` itself should propagate.
    """
    if not isinstance(restore_error, Exception) or isinstance(
        restore_error, Quel3HardwareStateError
    ):
        return
    if body_error is not None and not isinstance(body_error, Exception):
        raise body_error
    logger.error("Failed to restore the hardware configuration after %s", context)
    detail = "" if body_error is None else f" (sweep error: {body_error})"
    raise Quel3PortRestoreError(
        f"Failed to restore the hardware configuration after {context}: {restore_error}{detail}"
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
    ``check_qubit_spectroscopy.py``, ``check_control_amplitude.py``,
    ``check_resonator_qubit_mapping.py`` and ``check_resonator_spectroscopy.py`` once Qubex isolates and restores the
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
