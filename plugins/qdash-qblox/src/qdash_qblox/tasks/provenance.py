"""The provenance of a measurement, saved as a raw-data artifact next to its signal.

QDash saves raw-data artifacts before the analysis runs, so a provenance record written there
survives a failed fit. It holds the complete ``MeasurementResult.provenance`` (the replay
dataset's full digest and the calibration inputs it recorded, the software versions, whether a
schedule executed) together with what was requested, which the ``PreFitRawData`` alone does
not carry.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Final

import numpy as np

if TYPE_CHECKING:
    from pathlib import Path

    from qdash_qblox.backend import MeasurementResult

PROVENANCE_FORMAT: Final = "qdash-qblox-provenance/1"


def _plain(value: Any) -> Any:
    """Return ``value`` as JSON data; a non-finite number becomes its name, never a number."""
    if isinstance(value, np.ndarray):
        return [_plain(item) for item in value.tolist()]
    if isinstance(value, np.generic):
        return _plain(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, complex):
        return {"real": _plain(value.real), "imag": _plain(value.imag)}
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(item) for item in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


@dataclass(frozen=True)
class ProvenanceArtifact:
    """A JSON record of where one measurement's data came from (a ``RawDataArtifact``)."""

    extension: ClassVar[str] = "json"
    media_type: ClassVar[str] = "application/json"

    document: Mapping[str, Any]

    @classmethod
    def of(cls, result: MeasurementResult) -> ProvenanceArtifact:
        """Record ``result``'s origin, its complete provenance, and the request behind it."""
        request = result.request
        return cls(
            document=_plain(
                {
                    "format": PROVENANCE_FORMAT,
                    "program": request.name,
                    "element": request.element,
                    "origin": result.origin,
                    "acq_label": request.acq_label,
                    "axes": dict(request.axes),
                    "parameters": dict(request.parameters),
                    "inputs": dict(request.inputs),
                    "provenance": dict(result.provenance),
                }
            )
        )

    def write(self, path: Path) -> Path:
        """Write the record to ``path``."""
        path.write_text(
            json.dumps(_plain(self.document), indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        return path


__all__ = ["PROVENANCE_FORMAT", "ProvenanceArtifact"]
