"""Schemas for the topology template routes."""

from pydantic import BaseModel, Field

from qdash.common.config.topology import (
    MuxesSource,
    QubitPosition,
    TopologyDefinition,
    VisualizationConfig,
)


class TopologySummary(BaseModel):
    """One topology template in the list."""

    id: str
    name: str
    num_qubits: int


class TopologyListResponse(BaseModel):
    """Topology templates, optionally only those of one size."""

    topologies: list[TopologySummary]


class TopologyDetail(BaseModel):
    """A topology template with the MUX membership every client renders.

    The fields of :class:`TopologyDefinition` plus the derived ``mux_slots`` and
    ``standalone_qubits``. It is not a subclass because those two names are methods there.
    """

    id: str
    name: str
    description: str
    grid_size: int
    num_qubits: int
    layout_type: str = Field(description="Layout type: grid, hex, linear")
    direction_convention: str = Field(
        description="Coupling direction convention: 'checkerboard_cr' means [control, target] order based on (row+col)%2 parity",
    )
    qubits: dict[int, QubitPosition]
    couplings: list[list[int]]
    muxes: dict[int, list[int]] = Field(
        description=(
            "MUX ID to member qubit IDs. A member's array index is its local slot; "
            "qubits no MUX lists are standalone"
        ),
    )
    muxes_source: MuxesSource = Field(
        description="Derived: canonical 'muxes' or the legacy 'mux' variant it was read from",
    )
    visualization: VisualizationConfig
    mux_slots: dict[int, int] = Field(
        description="Qubit ID to its hardware slot within its MUX, for every multiplexed qubit"
    )
    standalone_qubits: list[int] = Field(
        description="Known qubits that no MUX lists, in ascending order"
    )

    @classmethod
    def from_definition(cls, topology: TopologyDefinition) -> "TopologyDetail":
        """The template's fields with its derived MUX slots and standalone qubits."""
        return cls(
            **dict(topology),
            mux_slots=topology.mux_slots(),
            standalone_qubits=topology.standalone_qubits(),
        )


class TopologyResponse(BaseModel):
    """A topology template."""

    data: TopologyDetail
