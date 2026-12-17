"""The MUX layout Qubex drives, checked against a QDash MUX mapping."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.plugin_sdk import MuxMappingError
from qdash.plugin_sdk.qubit import canonical_qid

if TYPE_CHECKING:
    from qdash.plugin_sdk import MuxMappingProtocol

QUBEX_MUX_SIZE = 4
"""Qubits per MUX that Qubex assumes (``qubex.constants.MUX_SIZE``)."""


def qubex_mux_mapping_errors(mapping: MuxMappingProtocol) -> list[str]:
    """Ways ``mapping`` disagrees with the MUX layout Qubex derives on its own.

    Qubex does not read QDash topologies. It places qubit index ``i`` in MUX
    ``i // 4`` on control slot ``i % 4`` (``LatticeGraph.get_mux_of_qubit``,
    ``get_indices_in_mux``), and binds each ``wiring.yaml`` ``ctrl`` port to
    that qubit. A mapping is compatible only when no known qubit is standalone
    and every MUX ``N`` lists a prefix of ``[4N, 4N+1, 4N+2, 4N+3]`` in that
    order, so that QDash's MUX and slot for each qubit are the ones Qubex
    drives. Qubex has no notion of a non-multiplexed qubit, so a standalone
    qubit is never treated as if it were in MUX ``i // 4``.
    """
    if mapping.unbounded or mapping.source == "legacy_topology":
        # The legacy conventions are Qubex's own layout by construction.
        return []
    errors: list[str] = []
    standalone = mapping.standalone_qids
    if standalone:
        errors.append(
            f"qubits [{', '.join(standalone)}] are standalone (in no MUX), which Qubex cannot drive"
        )
    for mux_id in mapping.mux_ids:
        members = mapping.qids_of(mux_id)
        expected = tuple(str(QUBEX_MUX_SIZE * mux_id + slot) for slot in range(QUBEX_MUX_SIZE))
        if len(members) > QUBEX_MUX_SIZE or members != expected[: len(members)]:
            errors.append(
                f"MUX {mux_id} lists qubits [{', '.join(members)}] but Qubex drives "
                f"[{', '.join(expected[: len(members)])}] in that slot order"
            )
    return errors


def check_qubex_mux_mapping(mapping: MuxMappingProtocol) -> None:
    """Raise ``MuxMappingError`` when Qubex would drive different MUXes or slots.

    Call this before a Qubex ``Experiment`` is built or connected. Other
    backends accept any valid mapping and must not call it.
    """
    errors = qubex_mux_mapping_errors(mapping)
    if errors:
        raise MuxMappingError(
            f"The MUX layout of {mapping.label()} is not supported by the Qubex backend: "
            + "; ".join(errors)
            + ". Qubex assigns qubit i to MUX i // 4 on slot i % 4, so each MUX N must list "
            "qubits 4N, 4N+1, 4N+2, 4N+3 in this order (trailing qubits may be omitted) and "
            "every qubit must belong to a MUX. Edit muxes in the topology template, or run "
            "the chip on a non-Qubex backend."
        )


def legacy_mux_qids(qid: str | int) -> list[str]:
    """Members of ``qid``'s MUX in slot order under Qubex's own ``qid // 4`` layout."""
    mux_id = int(canonical_qid(qid)) // QUBEX_MUX_SIZE
    return [str(QUBEX_MUX_SIZE * mux_id + slot) for slot in range(QUBEX_MUX_SIZE)]
