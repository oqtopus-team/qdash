"""Conversion of a version 1 pipeline spec to the current version."""

from __future__ import annotations

import copy
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, Field

from qdash.datamodel.calibration_pipeline.catalog import STEP_CATALOG
from qdash.datamodel.calibration_pipeline.defaults import SPEC_VERSION
from qdash.datamodel.one_qubit_execution_mode import ONE_QUBIT_STEP_EXECUTION_MODES
from qdash.datamodel.task_settings import task_parameters_from_run_parameters


class SpecMigration(BaseModel):
    """The result of converting a spec to the current version."""

    from_version: int
    spec: dict[str, Any]
    notes: list[str] = Field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.from_version != SPEC_VERSION


_V1_CUSTOM_STEPS = frozenset({"CustomOneQubit", "CustomTwoQubit"})
_V1_TASK_STEPS = frozenset(
    {
        "BringUp",
        "OneQubitCheck",
        "OneQubitFineTune",
        "CustomOneQubit",
        "TwoQubitCalibration",
        "CustomTwoQubit",
    }
)


def _unique_id(base: str, taken: set[str]) -> str:
    """``base`` with the lowest ``_<n>`` suffix (n >= 2) not in ``taken``."""
    nth = 2
    while f"{base}_{nth}" in taken:
        nth += 1
    return f"{base}_{nth}"


def _migrate_task_list(tasks: Sequence[Any], where: str, notes: list[str]) -> list[dict[str, Any]]:
    counts = Counter(task for task in tasks if isinstance(task, str))
    # Ids already claimed: explicit call_ids and the default id (the task name)
    # of every task listed once, so a generated suffix never collides with them.
    taken: set[str] = {task for task, count in counts.items() if count == 1}
    for task in tasks:
        if isinstance(task, Mapping):
            claimed = task.get("call_id") or task.get("name")
            if isinstance(claimed, str):
                taken.add(claimed)
    assigned: dict[str, list[str]] = {}
    converted: list[dict[str, Any]] = []
    for task in tasks:
        if not isinstance(task, str):
            # Already a call; keep it so validation reports anything wrong with it.
            converted.append(dict(task) if isinstance(task, Mapping) else task)
            continue
        call: dict[str, Any] = {"name": task}
        if counts[task] > 1:
            call_id = task if task not in taken else _unique_id(task, taken)
            taken.add(call_id)
            assigned.setdefault(task, []).append(call_id)
            call["call_id"] = call_id
        converted.append(call)
    for task, ids in assigned.items():
        notes.append(
            f"{where}: {task!r} runs {len(ids)} times; assigned call_ids {', '.join(ids)}. "
            "Rename them to describe each call."
        )
    return converted


def _migrate_step_ids(steps: list[Any], notes: list[str]) -> None:
    """Give repeated built-in calibration steps unique step_ids.

    Version 1 allowed the same built-in step twice; version 2 identifies each
    calibration step by a unique step_id that defaults to the step's name. The
    first step keeps its default, later ones get ``<name>_2``, ... skipping ids a
    custom step's name or an explicit step_id already uses. Filters without a
    step reference still read the latest OneQubitFineTune/OneQubitCheck result,
    so renaming does not change what they read.
    """
    taken: set[str] = set()
    for step in steps:
        if not isinstance(step, Mapping) or step.get("type") not in STEP_CATALOG:
            continue
        entry = STEP_CATALOG[step["type"]]
        if entry.kind != "calibration":
            continue
        own = step.get("step_name") if step["type"] in _V1_CUSTOM_STEPS else step.get("step_id")
        if isinstance(own, str):
            taken.add(own)
        elif step["type"] in _V1_CUSTOM_STEPS:
            taken.add(entry.name)
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or step.get("type") not in STEP_CATALOG:
            continue
        if step["type"] in _V1_CUSTOM_STEPS or step.get("step_id") is not None:
            continue
        entry = STEP_CATALOG[step["type"]]
        if entry.kind != "calibration":
            continue
        if entry.name not in taken:
            taken.add(entry.name)
            continue
        new_id = _unique_id(entry.name, taken)
        taken.add(new_id)
        step["step_id"] = new_id
        notes.append(
            f"steps[{index}]: {step['type']} repeats step_id {entry.name!r}; assigned "
            f"step_id {new_id!r}. Rename it to describe the step."
        )


# One-qubit steps of a version 1 spec carried ``mode``. Version 2 replaced it with
# ``execution_mode`` and renamed the values; the old names are listed here only
# to name the replacement in the rejection message, never to convert a spec.
_V1_MODE_STEPS = frozenset({"OneQubitCheck", "OneQubitFineTune", "CustomOneQubit"})
_FORMER_ONE_QUBIT_MODE_NAMES: dict[str, str] = {
    "synchronized": "parallel_by_round",
    "scheduled": "parallel_by_mux",
    "serial": "sequential",
}


class LegacyExecutionModeError(ValueError):
    """A version 1 spec uses the removed one-qubit ``mode`` or a former mode name.

    The migration does not convert these: the step owner chooses the
    ``execution_mode``. ``problems`` holds one ``(path, message)`` per step.
    """

    def __init__(self, problems: list[tuple[str, str]]) -> None:
        self.problems = problems
        super().__init__("; ".join(f"{path}: {message}" for path, message in problems))


def _legacy_execution_mode_problems(steps: Sequence[Any]) -> list[tuple[str, str]]:
    problems: list[tuple[str, str]] = []
    for index, step in enumerate(steps):
        if not isinstance(step, Mapping) or step.get("type") not in _V1_MODE_STEPS:
            continue
        where = f"steps[{index}]"
        for key in ("mode", "execution_mode"):
            if key not in step:
                continue
            value = step[key]
            former = value if isinstance(value, str) else None
            if key == "execution_mode" and former not in _FORMER_ONE_QUBIT_MODE_NAMES:
                continue
            if key == "mode":
                removed = f"{where}.mode={value!r} uses the removed mode setting"
            else:
                removed = f"{where}.execution_mode={value!r} uses a removed mode name"
            current = None if former is None else _FORMER_ONE_QUBIT_MODE_NAMES.get(former, former)
            replacement = (
                f"set {where}.execution_mode={current!r} instead"
                if current in ONE_QUBIT_STEP_EXECUTION_MODES
                else f"set {where}.execution_mode to one of "
                + ", ".join(ONE_QUBIT_STEP_EXECUTION_MODES)
            )
            problems.append(
                (where, f"{removed}, which is not converted; {replacement} and resubmit")
            )
    return problems


def migrate_pipeline_spec(spec: Mapping[str, Any]) -> SpecMigration:
    """Convert a pipeline spec to version 2 without changing what it runs.

    Version 1 (no ``spec_version``) listed task names and kept run overrides in
    ``task_run_parameters`` keyed by task name. The conversion turns every name
    into a ``TaskCall`` (a task listed more than once in one step gets
    ``call_id`` values ``<Task>``, ``<Task>_2``, ..., skipping ids the step
    already uses), gives a repeated built-in calibration step a unique
    ``step_id`` (``<name>_2``, ...), and moves
    ``task_run_parameters`` into ``task_parameters`` with the same effect, since
    version 1 overrides applied to every occurrence of the task. A version 2 spec
    is returned unchanged. The function is pure and deterministic; it does not
    validate the result.

    A version 1 one-qubit step with ``mode``, or with ``execution_mode`` set to
    a former name (``synchronized``, ``scheduled``, ``serial``), raises
    :class:`LegacyExecutionModeError` naming the step and its
    ``execution_mode`` replacement: the conversion does not choose a mode.
    """
    version = spec.get("spec_version", 1)
    if version == SPEC_VERSION:
        return SpecMigration(from_version=SPEC_VERSION, spec=copy.deepcopy(dict(spec)))
    if version != 1:
        raise ValueError(f"unknown spec_version {version!r}; this QDash reads 1 and 2")

    converted = copy.deepcopy(dict(spec))
    converted.pop("spec_version", None)
    notes: list[str] = []
    steps = converted.get("steps")
    if isinstance(steps, list):
        legacy_modes = _legacy_execution_mode_problems(steps)
        if legacy_modes:
            raise LegacyExecutionModeError(legacy_modes)
        for index, step in enumerate(steps):
            if not isinstance(step, dict) or step.get("type") not in _V1_TASK_STEPS:
                continue
            tasks = step.get("tasks")
            if isinstance(tasks, list):
                step["tasks"] = _migrate_task_list(tasks, f"steps[{index}].tasks", notes)
        _migrate_step_ids(steps, notes)
    run_overrides = converted.pop("task_run_parameters", None)
    if run_overrides:
        canonical = task_parameters_from_run_parameters(run_overrides)
        task_parameters: dict[str, Any] = {}
        for name, entry in canonical.items():
            settings: dict[str, Any] = {"run": entry["run"]}
            if "update_calibration_parameters" in entry:
                settings["update_calibration_parameters"] = entry["update_calibration_parameters"]
            task_parameters[name] = settings
        converted["task_parameters"] = task_parameters
        notes.append("task_run_parameters moved to task_parameters.<task>.run")
    result = {"spec_version": SPEC_VERSION, **converted}
    return SpecMigration(from_version=1, spec=result, notes=notes)
