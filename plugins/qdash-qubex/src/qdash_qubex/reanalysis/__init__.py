"""Preview reanalysis of Qubex tasks' stored raw figures and raw data.

The ``qubex`` manifest lists :data:`REANALYSIS` as its ``ReanalysisSpec``: the spectroscopy
analyzers re-analyze a stored raw figure, and the ``CheckT1`` analyzer re-fits the stored
NetCDF raw data offline. The analyzers import NumPy, SciPy, Plotly, and netCDF4 only when
QDash first calls one, so importing the manifest stays light.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.plugin_sdk import ReanalysisSpec, TaskReanalyzer

if TYPE_CHECKING:
    from qdash.plugin_sdk import ReanalysisRequest, ReanalysisResult

RESONATOR_TASK_NAME = "CheckResonatorSpectroscopy"
QUBIT_TASK_NAME = "CheckQubitSpectroscopy"
T1_TASK_NAME = "CheckT1"


def analyze_resonator_spectroscopy(request: ReanalysisRequest) -> ReanalysisResult:
    """Re-run ``CheckResonatorSpectroscopy``'s analysis; see the ``spectroscopy`` module."""
    from qdash_qubex.reanalysis import spectroscopy

    return spectroscopy.analyze_resonator_spectroscopy(request)


def analyze_qubit_spectroscopy(request: ReanalysisRequest) -> ReanalysisResult:
    """Re-run ``CheckQubitSpectroscopy``'s analysis; see the ``spectroscopy`` module."""
    from qdash_qubex.reanalysis import spectroscopy

    return spectroscopy.analyze_qubit_spectroscopy(request)


def analyze_t1(request: ReanalysisRequest) -> ReanalysisResult:
    """Re-fit ``CheckT1``'s decay from its stored NetCDF raw data; see the ``t1`` module."""
    from qdash_qubex.reanalysis import t1

    return t1.analyze_t1(request)


REANALYSIS = ReanalysisSpec(
    analyzers=(
        TaskReanalyzer(RESONATOR_TASK_NAME, analyze_resonator_spectroscopy),
        TaskReanalyzer(QUBIT_TASK_NAME, analyze_qubit_spectroscopy),
        TaskReanalyzer(T1_TASK_NAME, analyze_t1, reads_raw_data=True),
    )
)
