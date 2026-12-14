from typing import Any, Protocol, runtime_checkable

from ruamel.yaml.comments import CommentedMap

from qdash.plugin_sdk import BaseBackend
from qdash.repository.initialize import initialize_repository
from qdash.workflow.worker.flows.push_props.formatter import format_number
from qdash.workflow.worker.flows.push_props.io import ChipPropertyYAMLHandler
from qdash.workflow.worker.flows.push_props.models import (
    ChipProperties,
    CouplingProperties,
    QubitProperties,
)
from qdash.workflow.worker.flows.push_props.processor import _process_data, metric_unit_families


@runtime_checkable
class _QubitLabeler(Protocol):
    """A backend session that names qubits the way the props file keys them."""

    def get_qubit_label(self, index: int) -> str: ...


qubit_field_map = {
    "qubit_frequency": "qubit_frequency",
    "qubit_anharmonicity": "qubit_anharmonicity",
    # resonator_frequency is deliberately left out of the exported qubit properties.
    "t1": "t1",
    "t1_average": "t1_average",
    "t2_echo": "t2_echo",
    "t2_echo_average": "t2_echo_average",
    "t2_star": "t2_star",
    "average_readout_fidelity": "average_readout_fidelity",
    "x90_gate_fidelity": "x90_gate_fidelity",
    "x180_gate_fidelity": "x180_gate_fidelity",
}

coupling_field_map = {
    "static_zz_interaction": "static_zz_interaction",
    "qubit_qubit_coupling_strength": "qubit_qubit_coupling_strength",
    "zx90_gate_fidelity": "zx90_gate_fidelity",
    "bell_state_fidelity": "bell_state_fidelity",
}


def _normalize_qubit_data(data: dict[str, Any]) -> dict[str, Any]:
    """Map legacy QDash parameter names to their canonical Qubex-aligned names."""
    normalized = dict(data)
    if "qubit_anharmonicity" not in normalized and "anharmonicity" in normalized:
        normalized["qubit_anharmonicity"] = normalized["anharmonicity"]
    normalized.pop("anharmonicity", None)
    return normalized


def merge_properties(
    base_props: CommentedMap, chip_props: ChipProperties, chip_id: str = "64Qv1"
) -> CommentedMap:
    """Merge chip properties into the base properties map."""

    def update_if_different(section: str, key: str, value: float | str | None) -> None:
        if value is None:
            return
        if chip_id not in base_props:
            base_props[chip_id] = CommentedMap()

        if section not in base_props[chip_id]:
            base_props[chip_id][section] = CommentedMap()

        section_map = base_props[chip_id].get(section)
        if section_map is None:
            section_map = CommentedMap()
            base_props[chip_id][section] = section_map
        old_value = section_map.get(key)
        if old_value != value:
            section_map[key] = format_number(value)

    for qid, qubit in chip_props.qubits.items():
        for field, value in qubit.model_dump(exclude_none=True).items():
            if (field == "x90_gate_fidelity" and value > 1.0) or (
                field == "x180_gate_fidelity" and value > 1.0
            ):
                update_if_different(field, qid, None)
            else:
                update_if_different(field, qid, value)
    for cid, coupling in chip_props.couplings.items():
        for field, value in coupling.model_dump(exclude_none=True).items():
            if field == "zx90_gate_fidelity" and (value > 1.0):
                update_if_different(field, cid, None)
            else:
                update_if_different(field, cid, value)
    return base_props


def get_chip_properties(
    qubit_models: dict[str, Any],
    coupling_models: dict[str, Any],
    backend: BaseBackend,
    within_24hrs: bool = False,
    cutoff_hours: int = 24,
    *,
    chip_id: str,
) -> tuple[ChipProperties, dict[str, Any]]:
    """Extract chip properties from individual QubitDocument/CouplingDocument collections.

    Args:
        qubit_models: Dict of qubit ID to QubitDocument (from repository)
        coupling_models: Dict of coupling ID to CouplingDocument (from repository)
        backend: Connected backend whose instance names qubits with ``get_qubit_label``
        chip_id: Chip whose qubit count (the digits of the ID) sizes the properties
        within_24hrs: Filter to data within last 24 hours
        cutoff_hours: Cutoff hours for time filtering

    Returns:
        Tuple of (ChipProperties, stats_dict) where stats_dict contains data availability info
    """
    props = ChipProperties()
    stats = {
        "total_qubits": 0,
        "qubits_with_recent_data": 0,
        "total_couplings": 0,
        "couplings_with_recent_data": 0,
        "cutoff_hours": cutoff_hours,
    }
    import re

    match = re.search(r"\d+", chip_id)
    if not match:
        raise ValueError(f"No digits found in chip_id: {chip_id}")
    n = int(match.group())
    exp = backend.get_instance()
    if exp is None:
        raise RuntimeError("Backend experiment instance is not initialized")
    if not isinstance(exp, _QubitLabeler):
        raise TypeError(
            f"Backend {backend.name!r} session cannot label qubits; props export needs "
            "get_qubit_label(index)"
        )
    for i in range(n):
        props.qubits[exp.get_qubit_label(i)] = QubitProperties()
    # Read metrics.yaml once for every qubit and coupling.
    unit_families = metric_unit_families()

    # Use individual QubitDocument models (scalable for 256+ qubits)
    for qid, q in qubit_models.items():
        stats["total_qubits"] += 1
        qubit_props = _process_data(
            _normalize_qubit_data(q.data),
            qubit_field_map,
            QubitProperties,
            within_24hrs,
            cutoff_hours,
            unit_families=unit_families,
        )
        props.qubits[exp.get_qubit_label(int(qid))] = qubit_props

        # Check if qubit has any recent data
        if within_24hrs and any(
            getattr(qubit_props, field, None) is not None for field in qubit_field_map.values()
        ):
            stats["qubits_with_recent_data"] += 1

    # Use individual CouplingDocument models (scalable for 256+ qubits)
    for cid, c in coupling_models.items():
        source, target = cid.split("-")
        cid_str = f"{exp.get_qubit_label(int(source))}-{exp.get_qubit_label(int(target))}"
        stats["total_couplings"] += 1
        coupling_props = _process_data(
            c.data,
            coupling_field_map,
            CouplingProperties,
            within_24hrs,
            cutoff_hours,
            unit_families=unit_families,
        )
        props.couplings[cid_str] = coupling_props

        # Check if coupling has any recent data
        if within_24hrs and any(
            getattr(coupling_props, field, None) is not None
            for field in coupling_field_map.values()
        ):
            stats["couplings_with_recent_data"] += 1

    return props, stats


def create_chip_properties(
    username: str,
    source_path: str,
    target_path: str,
    chip_id: str = "64Qv1",
    project_id: str | None = None,
    backend_name: str | None = None,
) -> None:
    """Create and write chip properties to a YAML file.

    ``backend_name`` names the backend that labels the qubits; the deployment's
    default backend if None.
    """
    initialize_repository()
    from qdash.repository import MongoChipRepository
    from qdash.repository.user import MongoUserRepository

    chip_repo = MongoChipRepository()
    if project_id is None:
        project_id = MongoUserRepository().get_default_project_id(username)
    if project_id is None:
        raise ValueError(f"Could not resolve project_id for user {username}")
    chip = chip_repo.find_by_id(project_id=project_id, chip_id=chip_id)
    if chip is None:
        raise ValueError(f"Chip {chip_id} not found in project {project_id}")

    # Fetch qubit and coupling models from individual documents (scalable)
    qubit_models = chip_repo.get_all_qubit_models(project_id, chip_id)
    coupling_models = chip_repo.get_all_coupling_models(project_id, chip_id)

    from qdash.common.config.plugins import get_default_backend
    from qdash.workflow.backends.factory import create_backend

    backend = create_backend(
        backend=backend_name if backend_name is not None else get_default_backend(),
        config={
            "task_type": "",
            "username": "admin",
            "qids": "",
            "note_path": "",
            "chip_id": chip_id,
            "project_id": project_id,
        },
    )
    props, _ = get_chip_properties(
        qubit_models, coupling_models, within_24hrs=False, backend=backend, chip_id=chip_id
    )

    handler = ChipPropertyYAMLHandler(source_path)
    base = handler.read()

    merged = merge_properties(base, props, chip_id=chip_id)
    handler.write(merged, target_path)


if __name__ == "__main__":
    create_chip_properties(
        "orangekame3",
        source_path="/app/config/qubex/64Qv1/properties/chip_properties.yaml",
        target_path="/app/config/qubex/64Qv1/properties/chip_properties.yaml",
    )
