"""Conversion of ``wiring.yaml`` MUX rows into the hardware-neutral ``WiringIR``.

Each row names a MUX and the ports of its ``read_out`` and ``ctrl`` modules. Each MUX claims
the readout and control modules of :func:`mux_module_resources`, so the conflicts match the
CR scheduler's and execution admission's, and carries the box types of its ports
(``"A"``, ``"B"``) as tags. A backend whose wiring file uses this row format, such as Qubex,
names the format and its controller family in the IR's metadata.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Final

from qdash.common.manual_rounds import mux_box_types
from qdash.common.wiring_resources import mux_module_resources
from qdash.plugin_sdk import WiringIR

WIRING_ROWS_SOURCE_FORMAT: Final = "wiring-rows"
"""``source_format`` of an IR whose caller names no more specific format."""


def wiring_rows_to_ir(
    wiring_config: Sequence[Mapping[str, Any]],
    *,
    source_format: str = WIRING_ROWS_SOURCE_FORMAT,
    controller_family: str | None = None,
) -> WiringIR:
    """The ``WiringIR`` of the MUX entries of a wiring file.

    MUX resources come from each entry's ``read_out`` and ``ctrl`` modules. A MUX listed
    twice merges its claims. The rows describe no per-qubit resources. ``source_format``
    and ``controller_family`` (when given) are recorded in the IR's metadata.
    """
    mux_resources: dict[int, set[str]] = {}
    mux_tags: dict[int, set[str]] = {}
    for entry in wiring_config:
        mux_id = int(entry["mux"])
        mux_resources.setdefault(mux_id, set()).update(mux_module_resources(dict(entry)))
        mux_tags.setdefault(mux_id, set()).update(mux_box_types(entry))
    metadata: dict[str, Any] = {"source_format": source_format}
    if controller_family is not None:
        metadata["controller_family"] = controller_family
    return WiringIR(mux_resources=mux_resources, mux_tags=mux_tags, metadata=metadata)
