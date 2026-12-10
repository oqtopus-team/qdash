"""Raw-data artifacts of calibration tasks, and wrapping of plain arrays for saving.

The models live in ``qdash.plugin_sdk.raw_data`` so plugins can build them without the
QDash server; they are re-exported here for existing callers. The repository saver only
needs ``save_netcdf``; plain arrays are wrapped in ``ArrayRawData`` before they reach it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np

from qdash.plugin_sdk.raw_data import ArrayRawData, NetCDFDataModel, PreFitRawData

if TYPE_CHECKING:
    from collections.abc import Iterable

    from qdash.plugin_sdk.raw_data import NetCDFArtifact

__all__ = ["ArrayRawData", "NetCDFDataModel", "PreFitRawData", "to_netcdf_artifacts"]


def to_netcdf_artifacts(raw_data: Iterable[Any]) -> list[NetCDFArtifact]:
    """Keep NetCDF-savable artifacts and wrap anything else as an ``ArrayRawData`` array."""
    return [
        data
        if callable(getattr(data, "save_netcdf", None))
        else ArrayRawData(data=np.asarray(data))
        for data in raw_data
    ]
