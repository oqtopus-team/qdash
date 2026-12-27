"""Device topology service for QDash API.

This module provides business logic for building and filtering quantum
device topologies, abstracting away the data assembly from the router.
"""

from __future__ import annotations

import io
import logging
from typing import TYPE_CHECKING, Any, Protocol

import matplotlib.colors as mcolors
import matplotlib.pyplot as plt
import networkx as nx

from qdash.api.schemas.device_topology import (
    Coupling,
    CouplingGateDuration,
    Device,
    DeviceTopologyRequest,
    MeasError,
    Position,
    Qubit,
    QubitGateDuration,
    QubitLifetime,
)
from qdash.api.services.device_topology_gate_durations import (
    DeviceGateDurations,
    NoteReaderProvider,
    backend_note_reader,
)
from qdash.common.config.topology import load_topology
from qdash.common.utils.datetime import ensure_timezone, now, to_datetime

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from qdash.repository.protocols import CalibrationNoteRepository, ChipRepository
    from qdash.repository.types import CalibrationEntity

logger = logging.getLogger(__name__)


class _RecordedExecution(Protocol):
    @property
    def backend(self) -> str | None: ...


class ExecutionBackendLookup(Protocol):
    """Finds the execution a calibration note was written by, to learn its backend."""

    def find_on_chip(
        self, project_id: str, chip_id: str, execution_id: str
    ) -> _RecordedExecution | None:
        """The project's execution with this ID, only when it ran on ``chip_id``."""
        ...


# Constants for position calculation
POSITION_SCALE = 50
POSITION_DIVISOR = 30


def _is_calibrated_since(calibrated_at: str | None, cutoff: datetime) -> bool:
    """Check whether the calibrated timestamp is at or after ``cutoff``."""
    if calibrated_at is None or calibrated_at == "":
        return False
    try:
        calibrated_at_dt = to_datetime(calibrated_at)
        if calibrated_at_dt is None:
            return False
        return bool(calibrated_at_dt >= cutoff)
    except Exception:
        return False


def _get_value_with_cutoff_fallback(
    data: dict[str, Any], cutoff: datetime | None, fallback: float
) -> float:
    """Get a calibrated value, or ``fallback`` when it is missing or older than ``cutoff``.

    A ``cutoff`` of ``None`` disables the freshness check.
    """
    value = data.get("value")
    if value is None:
        return fallback
    if cutoff is None or _is_calibrated_since(data.get("calibrated_at"), cutoff):
        return float(value)
    return fallback


def _qid_key(qid: str) -> str:
    """Return the canonical QDash qubit ID of a requested ``qid``, such as ``"5"`` for ``"05"``.

    Raises:
        ValueError: ``qid`` is not a decimal number.
    """
    if not qid.isdecimal():
        msg = f"Invalid qid format: {qid!r}"
        raise ValueError(msg)
    return str(int(qid))


def _normalize_coupling_key(control: str, target: str) -> str:
    """Normalize coupling key by sorting the qubits."""
    qubits = sorted([control, target])
    return f"{qubits[0]}-{qubits[1]}"


def _directional_topology_pairs(
    topology: Any, direction: str | None
) -> set[tuple[str, str]] | None:
    """Return allowed physical coupling directions from topology."""
    if direction in (None, "mix"):
        return None

    if direction == "forward":
        return {(str(control), str(target)) for control, target in topology.couplings}
    return {(str(target), str(control)) for control, target in topology.couplings}


def _matches_cr_direction(
    control: str,
    target: str,
    allowed_pairs: set[tuple[str, str]] | None,
) -> bool:
    if allowed_pairs is None:
        return True
    return (control, target) in allowed_pairs


class DeviceTopologyService:
    """Service for building and filtering quantum device topologies."""

    def __init__(
        self,
        chip_repository: ChipRepository,
        calibration_note_repository: CalibrationNoteRepository,
        execution_repository: ExecutionBackendLookup | None = None,
        note_reader_provider: NoteReaderProvider = backend_note_reader,
    ) -> None:
        self._chip_repo = chip_repository
        self._calibration_note_repo = calibration_note_repository
        self._execution_repo = execution_repository
        self._note_reader_provider = note_reader_provider

    def _note_backend(self, project_id: str, chip_id: str, execution_id: str) -> str | None:
        """The backend the note's execution ran on, or ``None`` when it is not recorded.

        ``None`` selects the deployment's default backend, as for notes written before
        executions stored their backend.
        """
        if self._execution_repo is None or not execution_id:
            return None
        execution = self._execution_repo.find_on_chip(project_id, chip_id, execution_id)
        if execution is None:
            return None
        return execution.backend or None

    def build_device_topology(
        self,
        project_id: str,
        request: DeviceTopologyRequest,
    ) -> Device:
        """Build a filtered device topology from calibration data.

        Parameters
        ----------
        project_id : str
            Project ID for scoping
        request : DeviceTopologyRequest
            Request with qubit list, conditions, and exclusions

        Returns
        -------
        Device
            Filtered device topology

        """
        latest = self._calibration_note_repo.find_latest_master_by_project(project_id=project_id)
        if latest is None:
            raise ValueError(f"No master calibration note found for project {project_id}")

        gate_durations = DeviceGateDurations.from_payload(
            self._note_reader_provider(
                self._note_backend(project_id, latest.chip_id, latest.execution_id)
            ).read_device_topology_gate_durations(latest.note)
        )

        chip_model = self._chip_repo.find_by_id(project_id=project_id, chip_id=latest.chip_id)
        if chip_model is None:
            raise ValueError(f"Chip {latest.chip_id} not found in project {project_id}")

        qubit_models = self._chip_repo.get_all_qubit_models(project_id, chip_model.chip_id)
        coupling_models = self._chip_repo.get_all_coupling_models(project_id, chip_model.chip_id)

        topology = load_topology(chip_model.topology_id)
        sorted_physical_ids = sorted(request.qubits, key=int)
        id_mapping = {pid: idx for idx, pid in enumerate(sorted_physical_ids)}

        reference = now()
        qubits = self._build_qubits(
            request,
            qubit_models,
            topology,
            id_mapping,
            gate_durations,
            reference=reference,
        )
        couplings = self._build_couplings(
            request, gate_durations, coupling_models, topology, id_mapping, reference=reference
        )

        filtered_qubits, filtered_couplings = self._apply_filters(qubits, couplings, request)

        return Device(
            name=request.name,
            device_id=request.device_id,
            qubits=filtered_qubits,
            couplings=filtered_couplings,
            calibrated_at=ensure_timezone(latest.timestamp) or "",
        )

    def _build_qubits(
        self,
        request: DeviceTopologyRequest,
        qubit_models: Mapping[str, CalibrationEntity],
        topology: Any,
        id_mapping: dict[str, int],
        gate_durations: DeviceGateDurations,
        reference: datetime | None = None,
    ) -> list[Qubit]:
        """Build qubit list from calibration data.

        ``reference`` is the time freshness windows are measured from; it defaults to now.
        """
        reference = reference or now()
        qubit_cutoff = request.condition.qubit_fidelity.resolve_cutoff(reference)
        readout_cutoff = request.condition.readout_fidelity.resolve_cutoff(reference)
        qubit_fidelity_metric = request.condition.qubit_fidelity.metric or "x90_gate_fidelity"
        qubits = []
        for qid in request.qubits:
            qubit_doc = qubit_models.get(qid)
            if qubit_doc is None:
                continue

            x90_gate_fidelity = _get_value_with_cutoff_fallback(
                qubit_doc.data.get(qubit_fidelity_metric, {}), qubit_cutoff, 0.25
            )
            t1 = _get_value_with_cutoff_fallback(qubit_doc.data.get("t1", {}), qubit_cutoff, 100.0)
            t2 = _get_value_with_cutoff_fallback(
                qubit_doc.data.get("t2_echo", {}), qubit_cutoff, 100.0
            )
            sx_duration = gate_durations.qubit_sx(_qid_key(qid))
            x_duration = gate_durations.qubit_x(_qid_key(qid))
            readout_fidelity_0 = _get_value_with_cutoff_fallback(
                qubit_doc.data.get("readout_fidelity_0", {}), readout_cutoff, 0.25
            )
            readout_fidelity_1 = _get_value_with_cutoff_fallback(
                qubit_doc.data.get("readout_fidelity_1", {}), readout_cutoff, 0.25
            )

            prob_meas1_prep0 = 1 - readout_fidelity_0
            prob_meas0_prep1 = 1 - readout_fidelity_1
            readout_fidelity = (readout_fidelity_0 + readout_fidelity_1) / 2
            readout_assignment_error = 1 - readout_fidelity

            qubit_pos = topology.qubits[int(qid)]
            qubits.append(
                Qubit(
                    id=id_mapping[qid],
                    physical_id=int(qid),
                    position=Position(
                        x=qubit_pos.col * POSITION_SCALE / POSITION_DIVISOR,
                        y=-1 * qubit_pos.row * POSITION_SCALE / POSITION_DIVISOR,
                    ),
                    fidelity=x90_gate_fidelity,
                    meas_error=MeasError(
                        prob_meas1_prep0=prob_meas1_prep0,
                        prob_meas0_prep1=prob_meas0_prep1,
                        readout_assignment_error=readout_assignment_error,
                    ),
                    qubit_lifetime=QubitLifetime(t1=t1, t2=t2),
                    gate_duration=QubitGateDuration(rz=0, sx=sx_duration, x=x_duration),
                )
            )

        # Normalize positions
        if qubits:
            min_x = min(q.position.x for q in qubits)
            min_y = min(q.position.y for q in qubits)
            for qubit in qubits:
                qubit.position.x -= min_x
                qubit.position.y -= min_y

        return qubits

    def _build_couplings(
        self,
        request: DeviceTopologyRequest,
        gate_durations: DeviceGateDurations,
        coupling_models: Mapping[str, CalibrationEntity],
        topology: Any,
        id_mapping: dict[str, int],
        reference: datetime | None = None,
    ) -> list[Coupling]:
        """Build coupling list from calibration data.

        ``reference`` is the time freshness windows are measured from; it defaults to now.
        """
        coupling_cutoff = request.condition.coupling_fidelity.resolve_cutoff(reference or now())
        couplings = []
        allowed_direction_pairs = _directional_topology_pairs(
            topology, request.condition.cr_direction
        )
        candidate_count = 0
        direction_skipped_count = 0
        direction_matched_samples: list[str] = []
        coupling_fidelity_metric = (
            request.condition.coupling_fidelity.metric or "zx90_gate_fidelity"
        )
        couplings_by_control = gate_durations.couplings_by_control()
        # Parsed on first use, as before, so a malformed exclusion fails only when it matters.
        excluded_couplings: set[str] | None = None
        for qid in request.qubits:
            for entry in couplings_by_control.get(_qid_key(qid), []):
                candidate_count += 1
                control, target = entry.control, entry.target
                if not _matches_cr_direction(control, target, allowed_direction_pairs):
                    direction_skipped_count += 1
                    continue

                if len(direction_matched_samples) < 8:
                    direction_matched_samples.append(f"{control}-{target}")

                cr_duration = entry.rzx90

                coupling_key = f"{control}-{target}"
                coupling_doc = coupling_models.get(coupling_key)
                coupling_data = (
                    coupling_doc.data.get(coupling_fidelity_metric, {}) if coupling_doc else {}
                )
                zx90_gate_fidelity = _get_value_with_cutoff_fallback(
                    coupling_data, coupling_cutoff, fallback=0.25
                )

                if control in id_mapping and target in id_mapping:
                    current_coupling = _normalize_coupling_key(control, target)
                    if excluded_couplings is None:
                        excluded_couplings = {
                            _normalize_coupling_key(*c.split("-"))
                            for c in request.exclude_couplings
                        }
                    if current_coupling not in excluded_couplings:
                        couplings.append(
                            Coupling(
                                control=id_mapping[control],
                                target=id_mapping[target],
                                fidelity=zx90_gate_fidelity,
                                gate_duration=CouplingGateDuration(rzx90=cr_duration),
                            )
                        )
        logger.info(
            "device_topology CR direction filter: direction=%s candidates=%d skipped_by_direction=%d built=%d sample=%s",
            request.condition.cr_direction,
            candidate_count,
            direction_skipped_count,
            len(couplings),
            direction_matched_samples,
        )
        return couplings

    def _apply_filters(
        self,
        qubits: list[Qubit],
        couplings: list[Coupling],
        request: DeviceTopologyRequest,
    ) -> tuple[list[Qubit], list[Coupling]]:
        """Apply fidelity filters and optional largest-component extraction."""
        filtered_qubits = [
            q
            for q in qubits
            if request.condition.qubit_fidelity.min
            <= q.fidelity
            <= request.condition.qubit_fidelity.max
        ]
        filtered_qubits = [
            q
            for q in filtered_qubits
            if (
                request.condition.readout_fidelity.min
                <= 1 - q.meas_error.readout_assignment_error
                <= request.condition.readout_fidelity.max
            )
        ]
        valid_qubit_ids = {q.id for q in filtered_qubits}

        filtered_couplings = [
            c
            for c in couplings
            if (
                request.condition.coupling_fidelity.min
                <= c.fidelity
                <= request.condition.coupling_fidelity.max
                and c.control in valid_qubit_ids
                and c.target in valid_qubit_ids
            )
        ]

        if request.condition.only_maximum_connected:
            g = nx.Graph()
            for c in filtered_couplings:
                g.add_edge(c.control, c.target)
            components = list(nx.connected_components(g))
            if components:
                largest_component = max(components, key=len)
                filtered_qubits = [q for q in filtered_qubits if q.id in largest_component]
                filtered_couplings = [
                    c
                    for c in filtered_couplings
                    if c.control in largest_component and c.target in largest_component
                ]

        # Re-index IDs sequentially
        new_id_mapping = {q.id: i for i, q in enumerate(filtered_qubits)}
        for q in filtered_qubits:
            q.id = new_id_mapping[q.id]
        for c in filtered_couplings:
            c.control = new_id_mapping[c.control]
            c.target = new_id_mapping[c.target]

        return filtered_qubits, filtered_couplings

    @staticmethod
    def generate_plot(data: dict[str, Any]) -> bytes:
        """Generate a plot of the quantum device and return it as bytes."""
        g = nx.Graph()
        pos = {}
        for qubit in data["qubits"]:
            g.add_node(qubit["id"], physical_id=qubit["physical_id"], fidelity=qubit["fidelity"])
            pos[qubit["id"]] = (qubit["position"]["x"] * 100, qubit["position"]["y"] * 100)

        for coupling in data["couplings"]:
            g.add_edge(
                coupling["control"],
                coupling["target"],
                fidelity=coupling["fidelity"],
                gate_duration=coupling["gate_duration"]["rzx90"],
            )

        plt.rcParams["font.size"] = 14
        plt.rcParams["font.family"] = "sans-serif"

        fig, ax = plt.subplots(figsize=(15, 15))
        nx.draw_networkx_nodes(
            g,
            pos,
            node_color=[g.nodes[node]["fidelity"] for node in g.nodes],
            node_size=3000,
            cmap="viridis",
        )
        nx.draw_networkx_edges(g, pos, width=3)

        labels = {
            node: f"Q{g.nodes[node]['physical_id']}\n{g.nodes[node]['fidelity'] * 100:.2f}%"
            for node in g.nodes
        }
        nx.draw_networkx_labels(
            g, pos, labels, font_size=12, font_weight="bold", font_color="white"
        )

        edge_labels = nx.get_edge_attributes(g, "fidelity")
        edge_labels = {k: f"F={v:.2f}" for k, v in edge_labels.items()}
        nx.draw_networkx_edge_labels(g, pos, edge_labels, font_size=10, label_pos=0.3)

        qubit_number = len(g.nodes)
        coupling_number = len(g.edges)

        fidelity_values = list(nx.get_node_attributes(g, "fidelity").values())
        vmin, vmax = (min(fidelity_values), max(fidelity_values)) if fidelity_values else (0, 1)
        sm = plt.cm.ScalarMappable(cmap="viridis", norm=mcolors.Normalize(vmin=vmin, vmax=vmax))
        cbar = plt.colorbar(sm, ax=ax, label="Qubit Fidelity (%)", fraction=0.046, pad=0.04)
        cbar.ax.tick_params(labelsize=12)

        title = (
            f"Quantum Device: {data['name'].upper()}, "
            f"qubit: {qubit_number}, coupling: {coupling_number}"
        )
        ax.set_title(
            title,
            pad=20,
            fontsize=16,
            fontweight="bold",
        )

        if pos:
            x_coords = [coord[0] for coord in pos.values()]
            y_coords = [coord[1] for coord in pos.values()]
            margin = 50
            ax.set_xlim(min(x_coords) - margin, max(x_coords) + margin)
            ax.set_ylim(min(y_coords) - margin, max(y_coords) + margin)
        ax.axis("off")
        plt.tight_layout()

        buf = io.BytesIO()
        plt.savefig(buf, format="png", bbox_inches="tight", dpi=300)
        plt.close(fig)
        buf.seek(0)
        return buf.getvalue()
