"""Which qubits or couplings a calibration spec starts from."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

QubitIdPair = Annotated[list[str], Field(min_length=2, max_length=2)]


class CalibrationSpecTargets(BaseModel):
    """Which qubits or couplings the spec starts from.

    Set exactly one of qids, mux_ids and pairs to a nonempty list without duplicates.
    exclude_qids may be nonempty only with mux_ids.
    """

    model_config = ConfigDict(extra="forbid")

    qids: list[str] | None = Field(
        default=None,
        description=(
            'Qubit ids as QDash lists them, e.g. ["0", "1"]. Set exactly one of qids, '
            "mux_ids and pairs, as a nonempty list without duplicates."
        ),
    )
    mux_ids: list[int] | None = Field(
        default=None,
        description=(
            "MUX ids; every qubit of each MUX is a target. Set exactly one of qids, "
            "mux_ids and pairs, as a nonempty list without duplicates."
        ),
    )
    # Omitted from dumps when unset so specs without it keep their plan digest.
    pairs: list[QubitIdPair] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            'Directed coupling pairs [control, target], e.g. [["0", "1"], ["4", "5"]]; '
            "the candidate qubits are their qubits and the candidate couplings the pairs, "
            "in that direction. Set exactly one of qids, mux_ids and pairs."
        ),
    )
    # A plain default, unlike default_factory, appears in the JSON schema, so generated
    # clients treat the field as optional rather than nullable.
    exclude_qids: list[str] = Field(
        default=[],
        description="Qubits to leave out of the MUX targets. Must be empty with qids or pairs.",
    )

    @model_validator(mode="after")
    def _exactly_one_kind(self) -> CalibrationSpecTargets:
        kinds = [bool(self.qids), bool(self.mux_ids), bool(self.pairs)]
        if kinds.count(True) != 1:
            raise ValueError(
                "targets need exactly one of qids, mux_ids or pairs, and it must not be empty"
            )
        if (self.mux_ids is None or len(self.mux_ids) == 0) and self.exclude_qids:
            raise ValueError("exclude_qids only applies to mux_ids targets")
        if self.qids is not None and len(set(self.qids)) != len(self.qids):
            raise ValueError("qids contains duplicates")
        if self.mux_ids is not None and len(set(self.mux_ids)) != len(self.mux_ids):
            raise ValueError("mux_ids contains duplicates")
        if self.pairs is not None:
            directed = [(control, target) for control, target in self.pairs]
            if len(set(directed)) != len(directed):
                raise ValueError("pairs contains duplicates")
            for control, target in directed:
                if control == target:
                    raise ValueError(f"pair [{control!r}, {target!r}] couples a qubit with itself")
        return self

    def pair_qids(self) -> list[str]:
        """The qubits of ``pairs``, sorted as ``CouplingTargets`` sorts them; empty without pairs."""
        return sorted({qid for pair in self.pairs or [] for qid in pair})
