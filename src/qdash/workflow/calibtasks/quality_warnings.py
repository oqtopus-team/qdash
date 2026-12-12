"""Quality warnings several calibration tasks report on results they still accept.

The helpers live in ``qdash.plugin_sdk`` so backend plugins can report them without the
QDash server; this module keeps the workflow's import path.
"""

from qdash.plugin_sdk import (
    FREQUENCY_EDGE_MARGIN_GHZ,
    FREQUENCY_NEAR_WINDOW_EDGE,
    frequency_edge_warning,
)
from qdash.plugin_sdk.quality_warnings import FLOAT_TOLERANCE

__all__ = [
    "FLOAT_TOLERANCE",
    "FREQUENCY_EDGE_MARGIN_GHZ",
    "FREQUENCY_NEAR_WINDOW_EDGE",
    "frequency_edge_warning",
]
