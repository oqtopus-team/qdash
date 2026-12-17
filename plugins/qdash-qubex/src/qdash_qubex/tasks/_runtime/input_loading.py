"""Resolve declared Qubex task inputs from stored calibration data.

The functions here are free of repository access: ``QubexTask`` reads the stored
calibration through its backend and passes it in as role-keyed data sources.
"""

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from qdash.plugin_sdk import InputParameterModel, InputParameterSpec, ParameterModel, Unit
from qdash_qubex.tasks._runtime.input_units import stored_input_in_declared_unit

logger = logging.getLogger(__name__)

RoleDataSources = Mapping[str, Sequence[Mapping[str, Any]]]
InputDeclaration = InputParameterSpec | ParameterModel | None

_COPIED_METADATA = ("unit", "description", "calibrated_at", "execution_id", "task_id")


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
    declarations: Mapping[str, InputDeclaration],
    role_data_sources: RoleDataSources,
) -> None:
    """Populate ``input_parameters`` in place from the sources matching each ``qid_role``."""
    for param_name, declaration in declarations.items():
        if isinstance(declaration, (InputParameterSpec, ParameterModel)):
            lookup_key = declaration.parameter_name or param_name
            qid_role = declaration.qid_role
        else:
            lookup_key = param_name
            qid_role = ""
        sources = role_data_sources.get(qid_role, role_data_sources.get("", []))

        primary_keys: tuple[str, ...] = (lookup_key,)
        fallback_keys: tuple[str, ...] = ()
        if isinstance(declaration, InputParameterSpec):
            primary_keys += declaration.parameter_aliases
            fallback_keys = declaration.fallback_parameter_names

        db_value, resolved_name = _find_stored_value(sources, primary_keys, fallback_keys)
        if db_value is not None:
            if isinstance(db_value, dict):
                _apply_stored_value(
                    input_parameters, param_name, declaration, db_value, resolved_name
                )
        else:
            _apply_missing_value(input_parameters, param_name, declaration, lookup_key, qid_role)


def _find_stored_value(
    sources: Sequence[Mapping[str, Any]],
    primary_keys: tuple[str, ...],
    fallback_keys: tuple[str, ...],
) -> tuple[Any, str]:
    """Return the first stored value and the key it was found under.

    Source priority is preserved for equivalent names, but semantic fallbacks are
    only used when no canonical name or alias exists in any source.
    """
    for lookup_keys in (primary_keys, fallback_keys):
        for source in sources:
            for candidate_key in lookup_keys:
                if candidate_key in source:
                    return source[candidate_key], candidate_key
    return None, primary_keys[0]


def _apply_stored_value(
    input_parameters: dict[str, InputParameterModel],
    param_name: str,
    declaration: InputDeclaration,
    db_value: dict[str, Any],
    resolved_name: str,
) -> None:
    param = input_parameters[param_name]
    if isinstance(declaration, InputParameterSpec):
        if declaration.resolution == "default_only":
            return
        try:
            value, error, unit = stored_input_in_declared_unit(resolved_name, declaration, db_value)
            # Pydantic's ValidationError is a ValueError, so a malformed record is caught too.
            resolved = InputParameterModel(
                parameter_name=resolved_name,
                qid_role=declaration.qid_role,
                value=value,
                value_type=declaration.value_type,
                error=error,
                unit=unit,
                description=db_value.get("description", declaration.description),
                ui_group=declaration.ui_group,
                ui_group_collapsed=declaration.ui_group_collapsed,
                calibrated_at=db_value.get("calibrated_at", param.calibrated_at),
                execution_id=db_value.get("execution_id", ""),
                task_id=db_value.get("task_id", ""),
            )
        except ValueError as exc:
            if declaration.resolution != "database_optional":
                raise
            # An optional input whose stored record is malformed, or whose unit is missing or
            # unconvertible, is treated as absent: the task skips what depends on it instead
            # of failing or misreading it.
            logger.warning(
                "Ignoring optional input %r for role %r: %s",
                param_name,
                declaration.qid_role,
                exc,
            )
            return
        input_parameters[param_name] = resolved
    elif declaration is None:
        input_parameters[param_name] = InputParameterModel(
            value=db_value.get("value", 0),
            unit=db_value.get("unit", ""),
            description=db_value.get("description", ""),
        )
    else:
        if "value" in db_value:
            param.value = db_value["value"]
        for metadata_name in _COPIED_METADATA:
            if metadata_name in db_value:
                setattr(param, metadata_name, db_value[metadata_name])


def _apply_missing_value(
    input_parameters: dict[str, InputParameterModel],
    param_name: str,
    declaration: InputDeclaration,
    lookup_key: str,
    qid_role: str,
) -> None:
    required = (
        isinstance(declaration, InputParameterSpec)
        and declaration.resolution == "database_required"
    ) or (
        isinstance(declaration, ParameterModel)
        and declaration.source == "database"
        and declaration.required
    )
    if required:
        raise ValueError(
            f"Required input parameter '{lookup_key}' for role "
            f"'{qid_role or 'self'}' was not found in the calibration database"
        )
    if declaration is None:
        # Deprecated compatibility behavior for legacy declarations.
        input_parameters[param_name] = InputParameterModel(
            unit=Unit.none,
            description=f"Parameter {param_name} not found in DB",
        )
    # Otherwise the instance keeps the explicit default it was initialized with.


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
