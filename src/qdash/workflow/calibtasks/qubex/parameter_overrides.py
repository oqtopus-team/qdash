"""Temporarily apply task-level control parameter overrides to a Qubex session."""

import logging
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from typing import Any

from qdash.workflow.calibtasks.qubex.frequency_settings import backend_settings_for_frequency
from qdash.workflow.logging_config import run_logger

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
            with exp.modified_frequencies({label: control_frequency}):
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

        stack.enter_context(exp.modified_frequencies(frequency_overrides))
        yield


@contextmanager
def isolated_quel3_sweep_target(exp: Any, target_label: str) -> Generator[None, None, None]:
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

    Temporary QDash-side workaround: remove this helper and its call sites in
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
        f"[quel3] isolating {target_label} on {target_spec.port_id} "
        f"(co-resident: {[s.alias for s in port_specs if s is not target_spec]})"
    )
    body_failed = False
    try:
        # A failed isolation can leave the port partially deployed, so it also restores.
        controller.deploy_instruments(
            configuration=InstrumentConfiguration(instruments=(target_spec,)), append=False
        )
        yield
    except BaseException:
        body_failed = True
        raise
    finally:
        try:
            controller.deploy_instruments(
                configuration=InstrumentConfiguration(instruments=port_specs), append=False
            )
        except Exception:
            if not body_failed:
                raise
            logger.exception(
                "Failed to restore QuEL-3 port %s instruments after isolating %s",
                target_spec.port_id,
                target_label,
            )
