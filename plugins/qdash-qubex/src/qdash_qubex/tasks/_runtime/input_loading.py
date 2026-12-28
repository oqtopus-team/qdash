"""Resolve declared Qubex task inputs from stored calibration data.

Reading a stored record, converting it into the declared unit, and building its
``InputParameterModel`` are done by the SDK's ``resolve_database_inputs``. This module
adds what Qubex needs on top: a coupling task searches role-keyed data sources, a
missing required input is reported with its role, and a malformed optional record is
ignored instead of failing the task.

The functions here are free of repository access: ``QubexTask`` reads the stored
calibration through its backend and passes it in as role-keyed data sources.
"""

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from qdash.plugin_sdk import InputParameterModel, InputParameterSpec, resolve_database_inputs

logger = logging.getLogger(__name__)

RoleDataSources = Mapping[str, Sequence[Mapping[str, Any]]]


def qubit_role_data_sources(calib_data: Mapping[str, Any]) -> RoleDataSources:
    """Return the data sources searched for a single-qubit task."""
    return {"": [calib_data], "self": [calib_data]}


def coupling_role_data_sources(
    control_data: Mapping[str, Any],
    target_data: Mapping[str, Any],
    coupling_data: Mapping[str, Any],
) -> RoleDataSources:
    """Return the data sources searched for a coupling task, keyed by ``qid_role``.

    Control and target parameters fall back to the coupling document.
    """
    return {
        "control": [control_data, coupling_data],
        "target": [target_data, coupling_data],
        "coupling": [coupling_data],
        "": [coupling_data],
        "self": [coupling_data],
    }


def populate_input_parameters(
    input_parameters: dict[str, InputParameterModel],
    declarations: Mapping[str, InputParameterSpec],
    role_data_sources: RoleDataSources,
) -> None:
    """Populate ``input_parameters`` in place from the sources matching each ``qid_role``.

    A declaration reads its ``parameter_name`` (or its key) and ``parameter_aliases``
    from every source of its role before it reads any ``fallback_parameter_names``, and
    takes the first record with a value. An input that is not stored keeps its current
    model.

    Raises:
        ValueError: A ``database_required`` input is not stored, or a stored record of a
            required or defaulted input is malformed or not convertible to the declared
            unit. Such a record of a ``database_optional`` input is logged and ignored.
    """
    for key, declaration in declarations.items():
        if declaration.resolution == "default_only":
            continue
        sources = role_data_sources.get(declaration.qid_role, role_data_sources.get("", []))
        found = _find_stored_record(key, declaration, sources)
        if found is None:
            if declaration.resolution == "database_required":
                lookup_key = declaration.parameter_name or key
                msg = (
                    f"Required input parameter '{lookup_key}' for role "
                    f"'{declaration.qid_role or 'self'}' was not found in the calibration "
                    "database"
                )
                raise ValueError(msg)
            continue
        name, record = found
        current = {key: input_parameters[key]} if key in input_parameters else {}
        try:
            # Pydantic's ValidationError is a ValueError, so a malformed record is caught too.
            resolved = resolve_database_inputs({key: declaration}, {name: record}, current)
        except ValueError as exc:
            if declaration.resolution != "database_optional":
                raise
            # An optional input whose stored record is malformed, or whose unit is missing or
            # unconvertible, is treated as absent: the task skips what depends on it instead
            # of failing or misreading it.
            logger.warning(
                "Ignoring optional input %r for role %r: %s", key, declaration.qid_role, exc
            )
            continue
        input_parameters[key] = resolved.inputs[key]


def _find_stored_record(
    key: str, declaration: InputParameterSpec, sources: Sequence[Mapping[str, Any]]
) -> tuple[str, Mapping[str, Any]] | None:
    """Return the first stored record with a value, and the name it is stored under.

    Source order decides between equivalent names, but a semantic fallback name is only
    read when no source stores the canonical name or an alias.
    """
    primary_names = (declaration.parameter_name or key, *declaration.parameter_aliases)
    for names in (primary_names, declaration.fallback_parameter_names):
        for source in sources:
            for name in names:
                record = source.get(name)
                if isinstance(record, Mapping) and record.get("value") is not None:
                    return name, record
    return None


def resolve_stored_record(
    name: str, declaration: InputParameterSpec, record: Mapping[str, Any]
) -> InputParameterModel | None:
    """Read one stored ``record`` under ``name`` as ``declaration`` reads a database input.

    Returns ``None`` when the record has no value or the declaration is ``default_only``.

    Raises:
        ValueError: As ``resolve_database_inputs`` does for a record without a usable unit,
            or a ``pydantic.ValidationError`` for a malformed value.
    """
    lookup = declaration.model_copy(
        update={"parameter_name": name, "parameter_aliases": (), "fallback_parameter_names": ()}
    )
    return resolve_database_inputs({name: lookup}, {name: record}, {}).inputs.get(name)


def resolve_available_inputs(
    declarations: Mapping[str, InputParameterSpec],
    role_data_sources: RoleDataSources,
) -> dict[str, InputParameterModel]:
    """Resolve the declared inputs that have a value, without raising for missing ones.

    Each declaration is resolved as ``populate_input_parameters`` would, into fresh
    models. A declaration without a value, including a required one that is not
    stored, is left out instead of failing, so a caller that only records which
    calibration a result came from can still record the inputs that exist.
    """
    resolved: dict[str, InputParameterModel] = {}
    for name, declaration in declarations.items():
        candidate = {name: declaration.create_model()}
        try:
            populate_input_parameters(candidate, {name: declaration}, role_data_sources)
        except ValueError:
            continue
        if candidate[name].value is not None:
            resolved[name] = candidate[name]
    return resolved
