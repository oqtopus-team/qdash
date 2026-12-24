"""Raw-data artifacts of calibration tasks, and wrapping of other values for saving.

The models live in ``qdash.plugin_sdk.raw_data`` so plugins can build them without the
QDash server; import them from there. The repository saver writes ``RawDataArtifact``
objects; this module adapts everything else a task may return to that protocol.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np

from qdash.plugin_sdk.raw_data import ArrayRawData, RawDataArtifact

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from qdash.plugin_sdk.raw_data import NetCDFArtifact

__all__ = ["NetCDFArtifactAdapter", "to_netcdf_artifacts", "to_raw_data_artifacts"]


@dataclass(frozen=True)
class NetCDFArtifactAdapter:
    """Present an object with only ``save_netcdf`` (a Qubex ``DataModel``) as a raw artifact."""

    artifact: NetCDFArtifact
    extension: ClassVar[str] = "nc"
    media_type: ClassVar[str] = "application/x-netcdf"

    def write(self, path: Path) -> Path:
        """Write the wrapped artifact as NetCDF to ``path``."""
        self.artifact.save_netcdf(path)
        return path


def to_raw_data_artifacts(raw_data: Iterable[Any]) -> list[RawDataArtifact]:
    """Return ``raw_data`` as ``RawDataArtifact`` objects the repository saver can write.

    ``RawDataArtifact`` objects pass through; objects with only ``save_netcdf`` are adapted
    as NetCDF; anything else is wrapped as an ``ArrayRawData`` array.
    """
    artifacts: list[RawDataArtifact] = []
    for data in raw_data:
        if isinstance(data, RawDataArtifact):
            artifacts.append(data)
        elif callable(getattr(data, "save_netcdf", None)):
            artifacts.append(NetCDFArtifactAdapter(data))
        else:
            artifacts.append(ArrayRawData(data=np.asarray(data)))
    return artifacts


to_netcdf_artifacts = to_raw_data_artifacts
"""Former name of :func:`to_raw_data_artifacts`, kept for existing imports."""
