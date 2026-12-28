"""The content models of a calibration archive's two JSON members."""

import re
from typing import Any, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from qdash.api.schemas.project_import import MAX_IMPORT_ITEMS
from qdash.api.services.project_import.values import validate_portable_parameter
from qdash.common.utils.chip_id import validate_chip_id
from qdash.datamodel.project_import import ProjectImportSelectionModel

_QUBIT_ID_RE = re.compile(r"0|[1-9][0-9]{0,8}")
_COUPLING_ID_RE = re.compile(r"(0|[1-9][0-9]{0,8})-(0|[1-9][0-9]{0,8})")
_NAMESPACE_PATTERN = r"^[A-Za-z0-9_.-]+$"
# Shown in logs and audit records, so no control characters.
_PRINTABLE_PATTERN = r"^[^\x00-\x1f\x7f]+$"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_MAX_NAME_LENGTH = 256
# Qubits and couplings together, counted apart from parameters since a target may be empty.
MAX_ARCHIVE_TARGETS = 10_000

ArchivedTargets = dict[str, dict[str, dict[str, Any]]]


def entity_key(target_type: str, qid: str, name: str) -> str:
    """The ``source_entities`` key of one parameter."""
    return f"{target_type}:{qid}:{name}"


def _require_target_limit(count: int) -> None:
    if count > MAX_ARCHIVE_TARGETS:
        msg = f"the archive holds more than {MAX_ARCHIVE_TARGETS} qubits and couplings"
        raise ValueError(msg)


def _validated_targets(
    target_type: str, targets: ArchivedTargets, id_pattern: re.Pattern[str]
) -> ArchivedTargets:
    _require_target_limit(len(targets))
    validated: ArchivedTargets = {}
    for qid, parameters in targets.items():
        if not id_pattern.fullmatch(qid):
            msg = f"invalid {target_type} ID '{qid[:64]}'"
            raise ValueError(msg)
        validated[qid] = {}
        for name, parameter in parameters.items():
            if (
                not 0 < len(name) <= _MAX_NAME_LENGTH
                or "." in name
                or "\0" in name
                or name.startswith("$")
            ):
                msg = f"{target_type} {qid} has an invalid parameter name '{name[:64]}'"
                raise ValueError(msg)
            try:
                validated[qid][name] = validate_portable_parameter(parameter)
            except ValueError as exc:
                msg = f"{target_type} {qid} {name}: {exc}"
                raise ValueError(msg) from exc
    return validated


class CalibrationArchiveManifest(BaseModel):
    """Origin, format, and payload digest of an archive."""

    model_config = ConfigDict(extra="forbid")

    format: Literal["qdash-calibration-snapshot"]
    format_version: Literal[1]
    exported_at: AwareDatetime
    qdash_version: str = Field(max_length=128, pattern=_PRINTABLE_PATTERN)
    source_project_id: str = Field(max_length=256, pattern=_PRINTABLE_PATTERN)
    source_chip_id: str = Field(min_length=1, max_length=128)
    source_namespace: str | None = Field(
        None, min_length=1, max_length=128, pattern=_NAMESPACE_PATTERN
    )
    selection: ProjectImportSelectionModel
    payload_sha256: str = Field(pattern=_SHA256_PATTERN)


class CalibrationArchiveTopology(BaseModel):
    """Which topology the chip is laid out on, and a hash of its definition."""

    model_config = ConfigDict(extra="forbid")

    topology_id: str = Field(min_length=1, max_length=256)
    num_qubits: int = Field(ge=1)
    fingerprint: str = Field(pattern=_SHA256_PATTERN)


class CalibrationArchivePayload(BaseModel):
    """One chip's layout and current calibration parameters.

    ``source_entities`` maps ``<target type>:<qid>:<parameter name>`` to the exporting
    deployment's parameter version. ``topology_id`` is empty for a chip that names none.
    """

    model_config = ConfigDict(extra="forbid")

    chip_id: str = Field(max_length=128)
    size: int = Field(ge=1)
    topology_id: str = Field(max_length=256)
    topology: CalibrationArchiveTopology
    qubits: dict[str, dict[str, dict[str, Any]]]
    couplings: dict[str, dict[str, dict[str, Any]]]
    source_entities: dict[str, str]

    @field_validator("chip_id")
    @classmethod
    def _valid_chip_id(cls, value: str) -> str:
        return validate_chip_id(value)

    @field_validator("qubits")
    @classmethod
    def _valid_qubits(cls, targets: ArchivedTargets) -> ArchivedTargets:
        return _validated_targets("qubit", targets, _QUBIT_ID_RE)

    @field_validator("couplings")
    @classmethod
    def _valid_couplings(cls, targets: ArchivedTargets) -> ArchivedTargets:
        return _validated_targets("coupling", targets, _COUPLING_ID_RE)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _require_target_limit(len(self.qubits) + len(self.couplings))
        known = {
            entity_key(target_type, qid, name)
            for target_type, targets in (("qubit", self.qubits), ("coupling", self.couplings))
            for qid, parameters in targets.items()
            for name in parameters
        }
        if len(known) > MAX_IMPORT_ITEMS:
            msg = f"the archive holds more than {MAX_IMPORT_ITEMS} parameters"
            raise ValueError(msg)
        for key, entity_id in self.source_entities.items():
            if key not in known:
                msg = "source_entities names a parameter the archive does not hold"
                raise ValueError(msg)
            if not 0 < len(entity_id) <= 512:
                msg = "source_entities holds an invalid entity ID"
                raise ValueError(msg)
        return self
