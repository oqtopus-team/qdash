"""Every read of a chip's wiring: the scheduler's device, the target planners, and the
one-qubit and CR schedulers of the step runtime.

:func:`load_wiring` is the wiring a backend instance describes (its ``load_wiring_ir``,
else the ``wiring.yaml`` its ``WiringCapability`` names); the functions after it read a
backend's declared ``wiring.yaml`` by name, for callers without an instance.
:func:`resolve_mux_targets` is the qubits a run's MUX targets name on that wiring.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from qdash.common.mux_mapping import MuxMapping, MuxMappingError, canonical_qid
from qdash.plugin_sdk.wiring import wiring_rows, wiring_rows_to_ir

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence

    from qdash.plugin_sdk import BaseBackend, WiringIR

logger = logging.getLogger(__name__)


def load_wiring(backend: BaseBackend, chip_id: str) -> WiringIR | None:
    """The chip's wiring as ``backend`` gives it: its ``load_wiring_ir(chip_id)``, else the
    ``wiring.yaml`` its :class:`~qdash.plugin_sdk.WiringCapability` names; ``None``
    without either."""
    from qdash.plugin_sdk import WiringCapability

    # Asked of the instance: a backend whose wiring comes from its options (QM's QuAM
    # state) describes it only there.
    loaded = backend.load_wiring_ir(chip_id)
    if loaded is not None:
        return loaded
    capability = backend.get_capability(WiringCapability)
    path = capability.wiring_config_path(chip_id) if capability is not None else None
    if path is None or not path.exists():
        return None
    document = yaml.safe_load(path.read_text())
    return wiring_rows_to_ir(wiring_rows(document, chip_id, source=str(path)))


def declared_wiring_path(chip_id: str, backend_name: str | None = None) -> Path | None:
    """The ``wiring.yaml`` that backend ``backend_name`` declares for ``chip_id``, if any.

    ``backend_name`` defaults to the deployment's default backend. None means
    the backend keeps no wiring file (for example a database-only backend);
    the returned path is not checked for existence.
    """
    from qdash.plugin_sdk import WiringCapability
    from qdash.workflow.backends.adapters import resolve_backend_class_capability
    from qdash.workflow.backends.registry import backend_class

    wiring = resolve_backend_class_capability(backend_class(backend_name), WiringCapability)
    return None if wiring is None else wiring.wiring_config_path(chip_id)


def _read_wiring_file(chip_id: str, wiring_path: Path) -> list[dict[str, Any]]:
    if not wiring_path.exists():
        msg = f"Wiring config not found: {wiring_path}"
        raise FileNotFoundError(msg)

    yaml_data = yaml.safe_load(wiring_path.read_text())
    if chip_id in yaml_data:
        entries: list[dict[str, Any]] = yaml_data[chip_id]
        return entries
    return [entry for group in yaml_data.values() for entry in group]


def load_optional_wiring_config(
    chip_id: str,
    wiring_config_path: str | Path | None,
    *,
    backend_name: str | None = None,
) -> list[dict[str, Any]] | None:
    """MUX entries of the chip's ``wiring.yaml``, or None when there is no wiring to load.

    ``wiring_config_path`` defaults to the file that backend ``backend_name``
    declares for ``chip_id`` (see :func:`declared_wiring_path`). A top-level
    ``chip_id`` key selects that chip's list; otherwise the top-level keys are
    group names (e.g. ``"A2"``) whose lists are flattened in file order.

    None is returned only when ``wiring_config_path`` is None and the backend
    declares no wiring file, so the schedulers can tell a database-only
    backend from a misconfigured one.

    Raises:
        FileNotFoundError: The explicit or backend-declared wiring file does
            not exist.
    """
    if wiring_config_path is not None:
        return _read_wiring_file(chip_id, Path(wiring_config_path))
    wiring_path = declared_wiring_path(chip_id, backend_name)
    if wiring_path is None:
        return None
    return _read_wiring_file(chip_id, wiring_path)


def load_backend_wiring_ir(
    chip_id: str,
    *,
    backend_name: str | None = None,
    wiring_config_path: str | Path | None = None,
) -> WiringIR | None:
    """The chip's wiring as a ``WiringIR``, for QDash's scheduling.

    An explicit ``wiring_config_path`` is read as a Qubex ``wiring.yaml``. Otherwise
    backend ``backend_name`` (the deployment's default when None) converts its own wiring
    through ``BaseBackend.load_wiring_ir``; None means it describes none.

    Raises:
        FileNotFoundError: The explicit wiring file, or the one the backend reads, does
            not exist.
    """
    if wiring_config_path is not None:
        return wiring_rows_to_ir(_read_wiring_file(chip_id, Path(wiring_config_path)))
    from qdash.workflow.backends.registry import backend_class

    return backend_class(backend_name).load_wiring_ir(chip_id)


def build_qubit_to_mux_map(
    yaml_mux_list: list[dict[str, Any]], mux_mapping: MuxMapping | None = None
) -> dict[str, int]:
    """Build mapping from qubit ID to MUX ID for the wired MUXes.

    Membership comes from ``mux_mapping`` (the chip topology) and is joined to
    the wiring rows by MUX ID. Without a mapping the legacy convention applies:
    MUX_N controls qubits [4N, 4N+1, 4N+2, 4N+3].

    Raises:
        MuxMappingError: If a member slot has no control port in the wiring
    """
    mapping = mux_mapping if mux_mapping is not None else MuxMapping.legacy()
    mapping.check_wiring(yaml_mux_list)
    return mapping.qid_to_mux(
        entry["mux"] for entry in yaml_mux_list if mapping.has_mux(entry["mux"])
    )


def check_muxes_wired(
    chip_id: str, qids: Iterable[str], wired_qids: Collection[str], mux_mapping: MuxMapping
) -> None:
    """Refuse targets on a MUX of the topology that has no wiring row, so no hardware.

    A legacy chip (an unbounded mapping) passes: it has always skipped the MUXes
    outside its wiring.

    Raises:
        MuxMappingError: If the MUX of one of ``qids`` has no row in the wiring
    """
    if mux_mapping.unbounded:
        return
    unwired = sorted({mux_mapping.mux_of(qid) for qid in qids if qid not in wired_qids})
    if unwired:
        raise MuxMappingError(
            f"MUXes {unwired} of {mux_mapping.label()} have no row in the "
            f"wiring of chip {chip_id}; add them to wiring.yaml or leave them "
            "out of the targets"
        )


def expand_mux_targets(
    mux_mapping: MuxMapping,
    mux_ids: Sequence[int],
    exclude_qids: Sequence[str] | None = None,
    standalone_qids: Sequence[str] | None = None,
) -> list[str]:
    """The qubits of ``mux_ids``, less ``exclude_qids``, as the chip topology lists them.

    Members come from ``mux_mapping`` in local slot order. A MUX the
    mapping does not define is an error, never an arithmetic guess.
    ``standalone_qids`` are appended after the MUX members.

    Raises:
        ValueError: If no MUX IDs or standalone qubits are provided, a MUX is
            undefined, a ``standalone_qids`` entry is not standalone, or all
            qubits are excluded
    """
    standalone = [str(qid) for qid in standalone_qids or []]
    if len(mux_ids) == 0 and not standalone:
        msg = "No MUX IDs provided"
        raise ValueError(msg)
    not_standalone = [qid for qid in standalone if not mux_mapping.is_standalone(qid)]
    if not_standalone:
        raise MuxMappingError(
            f"Qubits {not_standalone} are not standalone qubits of the chip topology"
        )
    qids = mux_mapping.qids_for_muxes(mux_ids)
    qids += [qid for qid in dict.fromkeys(standalone) if qid not in qids]
    if exclude_qids is not None and len(exclude_qids) > 0:
        exclude_set = {canonical_qid(qid) for qid in exclude_qids}
        original_count = len(qids)
        qids = [qid for qid in qids if qid not in exclude_set]
        excluded_count = original_count - len(qids)
        if excluded_count > 0:
            logger.info("Excluded %s qubits from %s MUXes", excluded_count, len(mux_ids))
        if len(qids) == 0:
            msg = "All qubits were excluded"
            raise ValueError(msg)
    logger.info("Converting %s MUX IDs to %s qubit IDs", len(mux_ids), len(qids))
    return qids


def resolve_mux_targets(
    chip_id: str,
    mux_ids: Sequence[int],
    *,
    exclude_qids: Sequence[str] = (),
    mux_mapping: MuxMapping | None = None,
    backend_name: str | None = None,
) -> list[str]:
    """The qubits a run on ``mux_ids`` measures, in MUX then local slot order.

    Members come from ``mux_mapping`` (the legacy convention without one), less
    ``exclude_qids``. The ``wiring.yaml`` that backend ``backend_name`` declares must wire
    them, except on a legacy chip, whose unwired MUXes are left out. A backend that declares
    none keeps every member.

    Raises:
        FileNotFoundError: The backend-declared wiring file does not exist.
        ValueError: As :func:`expand_mux_targets` raises.
        MuxMappingError: A member slot has no control port, or a targeted MUX no wiring row.
    """
    mapping = mux_mapping if mux_mapping is not None else MuxMapping.legacy()
    qids = expand_mux_targets(mapping, mux_ids, exclude_qids)
    rows = load_optional_wiring_config(chip_id, None, backend_name=backend_name)
    if rows is None:
        return qids
    wired = build_qubit_to_mux_map(rows, mapping)
    check_muxes_wired(chip_id, qids, wired, mapping)
    return [qid for qid in qids if qid in wired]


class WiringResourceCache:
    """The chip's wiring rows and backend ``WiringIR``, each loaded once per scheduler.

    The rows come from ``wiring_config_path``, else from the file that backend
    ``backend_name`` declares. A backend that declares none is database-only: its rows
    are empty, :attr:`declared` turns False, and the schedulers fall back to the
    backend's ``WiringIR``.
    """

    def __init__(
        self,
        chip_id: str,
        wiring_config_path: str | Path | None = None,
        backend_name: str | None = None,
    ) -> None:
        self.chip_id = chip_id
        self.wiring_config_path = wiring_config_path
        self.backend_name = backend_name
        self._rows: list[dict[str, Any]] | None = None
        self._declared = True
        self._wiring_ir: WiringIR | None = None
        self._wiring_ir_loaded = False

    @property
    def declared(self) -> bool:
        """False once loading found that the backend declares no wiring file."""
        return self._declared

    def rows(self) -> list[dict[str, Any]]:
        """Wiring rows; empty when the backend declares no wiring.

        Raises:
            FileNotFoundError: If an explicit or backend-declared wiring file is missing.
        """
        if self._rows is None:
            rows = load_optional_wiring_config(
                self.chip_id, self.wiring_config_path, backend_name=self.backend_name
            )
            self._declared = rows is not None
            self._rows = rows if rows is not None else []
        return self._rows

    def wiring_ir(self) -> WiringIR | None:
        """The backend's ``WiringIR`` of the chip, or None when it describes none."""
        if not self._wiring_ir_loaded:
            self._wiring_ir = load_backend_wiring_ir(self.chip_id, backend_name=self.backend_name)
            self._wiring_ir_loaded = True
        return self._wiring_ir
