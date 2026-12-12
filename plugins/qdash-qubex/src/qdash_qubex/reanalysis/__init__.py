"""Preview reanalysis of the Qubex spectroscopy tasks' stored raw figures.

The ``qubex`` manifest lists :data:`REANALYSIS` as its ``ReanalysisSpec``. The analyzers
import NumPy, SciPy, and Plotly only when QDash first calls one, so importing the manifest
stays light.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.plugin_sdk import ReanalysisSpec, TaskReanalyzer

if TYPE_CHECKING:
    from qdash.plugin_sdk import ReanalysisRequest, ReanalysisResult

RESONATOR_TASK_NAME = "CheckResonatorSpectroscopy"
QUBIT_TASK_NAME = "CheckQubitSpectroscopy"


def analyze_resonator_spectroscopy(request: ReanalysisRequest) -> ReanalysisResult:
    """Re-run ``CheckResonatorSpectroscopy``'s analysis; see the ``spectroscopy`` module."""
    from qdash_qubex.reanalysis import spectroscopy

    return spectroscopy.analyze_resonator_spectroscopy(request)


def analyze_qubit_spectroscopy(request: ReanalysisRequest) -> ReanalysisResult:
    """Re-run ``CheckQubitSpectroscopy``'s analysis; see the ``spectroscopy`` module."""
    from qdash_qubex.reanalysis import spectroscopy

    return spectroscopy.analyze_qubit_spectroscopy(request)


REANALYSIS = ReanalysisSpec(
    analyzers=(
        TaskReanalyzer(RESONATOR_TASK_NAME, analyze_resonator_spectroscopy),
        TaskReanalyzer(QUBIT_TASK_NAME, analyze_qubit_spectroscopy),
    )
)
