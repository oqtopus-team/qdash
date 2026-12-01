"""Qubex backend LO/CNCO settings that realize a logical frequency override."""

from typing import Any


def backend_settings_for_frequency(
    exp: Any,
    *,
    qubit_label: str,
    resonator_label: str | None,
    target_label: str,
    frequency: float,
) -> dict[str, Any]:
    """Return ``modified_backend_settings`` kwargs that place ``target_label`` at ``frequency``.

    ``frequency`` is in GHz. The target must be the qubit's control line or its readout
    resonator (``R<qubit_label>`` unless ``resonator_label`` names another).
    """
    from qubex.system import MixingUtil
    from qubex.system.quel1.quel1_system_constants import CNCO_CENTER_CTRL_HZ

    resonator_label = resonator_label or "R" + qubit_label
    experiment_system = exp.ctx.experiment_system
    if target_label == qubit_label:
        box = experiment_system.get_control_box_for_qubit(qubit_label)
        ssb = box.traits.ctrl_ssb
        cnco_center = CNCO_CENTER_CTRL_HZ
    elif target_label == resonator_label:
        box = experiment_system.get_readout_box_for_qubit(qubit_label)
        ssb = box.traits.readout_ssb
        cnco_center = box.traits.readout_cnco_center
    else:
        raise ValueError(f"Unsupported target label for {qubit_label}: {target_label}")

    lo_freq, cnco_freq, _ = MixingUtil.calc_lo_cnco(
        frequency * 1e9,
        ssb=ssb,
        cnco_center=cnco_center,
    )
    return {
        "label": target_label,
        "lo_freq": lo_freq,
        "cnco_freq": cnco_freq,
        "fnco_freq": 0,
    }
