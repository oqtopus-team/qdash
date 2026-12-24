"""Analysis settings from a request's overrides and a task result's stored run parameters.

A stored task result keeps its run parameters as ``{name: {"value": ..., "value_type": ...}}``;
an override given with the request wins over the stored value, which wins over the default.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash_qubex.analysis.spectroscopy import (
    EstimateQubitFrequencyConfig,
    EstimateResonatorFrequencyConfig,
)

if TYPE_CHECKING:
    from qdash.plugin_sdk import ReanalysisRequest


def build_resonator_config(request: ReanalysisRequest) -> EstimateResonatorFrequencyConfig:
    """A resonator config; missing fields fall back to the stored run parameters."""
    defaults = EstimateResonatorFrequencyConfig()
    pick = request.setting
    return EstimateResonatorFrequencyConfig(
        num_resonators=int(pick("num_resonators", defaults.num_resonators)),
        high_power_min=pick("high_power_min", defaults.high_power_min),
        high_power_max=pick("high_power_max", defaults.high_power_max),
        low_power=pick("low_power", defaults.low_power),
        find_peaks_conf_high=defaults.find_peaks_conf_high,
        find_peaks_conf_low=defaults.find_peaks_conf_low,
        group_peaks_conf=defaults.group_peaks_conf,
        compose_resonances_conf=defaults.compose_resonances_conf,
        group_resonances_conf=defaults.group_resonances_conf,
    )


def build_qubit_config(request: ReanalysisRequest) -> EstimateQubitFrequencyConfig:
    """A qubit config; missing fields fall back to the stored run parameters."""
    defaults = EstimateQubitFrequencyConfig()
    pick = request.setting
    return EstimateQubitFrequencyConfig(
        binarize_threshold_sigma_plus=float(
            pick("binarize_threshold_sigma_plus", defaults.binarize_threshold_sigma_plus)
        ),
        binarize_threshold_sigma_minus=float(
            pick("binarize_threshold_sigma_minus", defaults.binarize_threshold_sigma_minus)
        ),
        top_power=float(pick("top_power", defaults.top_power)),
        f01_height_min=float(pick("f01_height_min", defaults.f01_height_min)),
        f01_moment_thresholds=defaults.f01_moment_thresholds,
        f12_distance_min=float(pick("f12_distance_min", defaults.f12_distance_min)),
        f12_distance_max=float(pick("f12_distance_max", defaults.f12_distance_max)),
        f12_height_min=float(pick("f12_height_min", defaults.f12_height_min)),
    )
