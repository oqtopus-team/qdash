"""Conversion of a QuEL-1 ``wiring.yaml`` into the hardware-neutral ``WiringIR``.

``wiring.yaml`` stays Qubex's native format; this module only reads its MUX entries. Each
MUX claims the readout and control modules of :func:`mux_module_resources`, so the
conflicts match the CR scheduler's and execution admission's, and carries its QuEL-1 box
types (``"A"``, ``"B"``) as tags.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Final

from qdash.common.manual_rounds import mux_box_types
from qdash.common.wiring_resources import mux_module_resources
from qdash.plugin_sdk import WiringIR

WIRING_YAML_SOURCE_FORMAT: Final = "qubex-wiring-yaml"


def wiring_rows_to_ir(wiring_config: Sequence[Mapping[str, Any]]) -> WiringIR:
    """The ``WiringIR`` of the MUX entries of a ``wiring.yaml``.

    MUX resources come from each entry's ``read_out`` and ``ctrl`` modules. A MUX listed
    twice merges its claims. The rows describe no per-qubit resources.
    """
    mux_resources: dict[int, set[str]] = {}
    mux_tags: dict[int, set[str]] = {}
    for entry in wiring_config:
        mux_id = int(entry["mux"])
        mux_resources.setdefault(mux_id, set()).update(mux_module_resources(dict(entry)))
        mux_tags.setdefault(mux_id, set()).update(mux_box_types(entry))
    return WiringIR(
        mux_resources=mux_resources,
        mux_tags=mux_tags,
        metadata={"source_format": WIRING_YAML_SOURCE_FORMAT, "controller_family": "quel1"},
    )
