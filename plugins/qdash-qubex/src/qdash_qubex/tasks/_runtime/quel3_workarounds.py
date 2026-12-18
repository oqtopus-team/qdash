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


class Quel3PortRestoreError(RuntimeError):
    """Restoring a QuEL-3 port's cached instruments after a sweep failed.

    The port is left in an unknown deployment, so later measurements on it cannot be
    trusted: callers must abort instead of treating this as a per-qubit failure.
    ``abort_batch_retry`` tells QDash not to retry the batch MUX by MUX.
    """

    abort_batch_retry = True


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
