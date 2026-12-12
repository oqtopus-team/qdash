"""Fits and conversions specific to Qubex calibration tasks and QuEL hardware.

The calibration tasks import these modules. ``spectroscopy`` holds the resonator and qubit
spectroscopy estimators, which the API's reanalysis also runs through
``qdash_qubex.reanalysis``; the base install provides the NumPy, SciPy, and Plotly they need.
"""
