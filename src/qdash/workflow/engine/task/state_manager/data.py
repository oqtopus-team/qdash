"""Calibration data operations for the task state manager."""

from collections.abc import Mapping, Sequence
from typing import Any

from qdash.datamodel.task import CalibDataModel
from qdash.plugin_sdk import ParameterModel

CalibDataSection = dict[str, dict[str, ParameterModel]]
"""The qubit or coupling section of ``CalibDataModel``, keyed by qid then parameter name."""

CalibDataSnapshot = dict[str, tuple[ParameterModel | None, ParameterModel]]
"""Per published name, the value a publish replaced (``None`` if it added the name) and the
value it published."""


def expand_published_parameters(
    output_parameters: Mapping[str, ParameterModel],
    publish_targets: Mapping[str, Sequence[str]] | None,
) -> dict[str, ParameterModel]:
    """Key output parameters by the calibration parameter names they publish.

    Parameters
    ----------
    output_parameters : Mapping[str, ParameterModel]
        Task outputs keyed by output name
    publish_targets : Mapping[str, Sequence[str]] | None
        Published parameter names per output name. An output that is missing
        from the mapping, or has no targets, publishes under its own name.

    Returns
    -------
    dict[str, ParameterModel]
        Parameters keyed by published name. A target that differs from the
        output name receives a copy carrying that name as ``parameter_name``.

    """
    published: dict[str, ParameterModel] = {}
    for output_name, parameter in output_parameters.items():
        targets = tuple(publish_targets.get(output_name, ())) if publish_targets is not None else ()
        for target in targets or (output_name,):
            if target in published:
                raise ValueError(f"Multiple outputs publish to '{target}'")
            if target == output_name:
                published[target] = parameter
            else:
                published[target] = parameter.model_copy(update={"parameter_name": target})
    return published


def publish_calib_data(
    section: CalibDataSection, qid: str, published: Mapping[str, ParameterModel]
) -> CalibDataSnapshot:
    """Write ``published`` into ``qid``'s calib_data and return what it replaced.

    calib_data never stores ``None``, so ``None`` in the snapshot means the
    parameter was absent.
    """
    current = section.setdefault(qid, {})
    snapshot: CalibDataSnapshot = {}
    for name, value in published.items():
        snapshot[name] = (current.get(name), value)
        current[name] = value
    return snapshot


def restore_calib_data(section: CalibDataSection, qid: str, snapshot: CalibDataSnapshot) -> None:
    """Undo :func:`publish_calib_data`: put back replaced values and remove added ones.

    A name that no longer holds the published value was overwritten since, by
    another task, and is left alone.
    """
    current = section.get(qid)
    if current is None:
        return
    for name, (previous, published) in snapshot.items():
        if current.get(name) is not published:
            continue
        if previous is None:
            del current[name]
        else:
            current[name] = previous


def clear_qubit_calib_data(
    calib_data: CalibDataModel, qid: str, parameter_names: list[str]
) -> None:
    """Clear specific parameters from qubit calibration data.

    Parameters
    ----------
    calib_data : CalibDataModel
        Container for calibration data
    qid : str
        Qubit ID
    parameter_names : list[str]
        Names of parameters to clear

    """
    if qid in calib_data.qubit:
        for name in parameter_names:
            calib_data.qubit[qid].pop(name, None)


def get_qubit_calib_data(calib_data: CalibDataModel, qid: str) -> dict[Any, Any]:
    """Get calibration data for a qubit.

    Parameters
    ----------
    calib_data : CalibDataModel
        Container for calibration data
    qid : str
        Qubit ID

    Returns
    -------
    dict
        The qubit calibration data

    """
    return dict(calib_data.qubit.get(qid, {}))
