"""Rejection of specs written for versions before 4, or with fields renamed since.

QDash does not convert older specs; it names each change a spec needs.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from qdash.datamodel.calibration_spec.defaults import SPEC_VERSION

# Output parameters that replace the step-level metrics the removed one-qubit steps
# derived: metric -> (task whose call produces it, output parameter of that call).
FORMER_ONE_QUBIT_METRICS: dict[str, tuple[str, str]] = {
    "x90_fidelity": ("X90InterleavedRandomizedBenchmarking", "x90_gate_fidelity"),
    "rb_fidelity": ("RandomizedBenchmarking", "fidelity"),
    "t1_average": ("CheckT1Average", "t1_average"),
    "t2_echo_average": ("CheckT2EchoAverage", "t2_echo_average"),
    "one_qubit_gate_coherence_limit": (
        "Check1QGateCoherenceLimit",
        "one_qubit_gate_coherence_limit",
    ),
}


def _metric_hint(metric: str) -> str:
    former = FORMER_ONE_QUBIT_METRICS.get(metric)
    if former is None:
        return 'e.g. call_id "X90InterleavedRandomizedBenchmarking" with metric "x90_gate_fidelity"'
    task, parameter = former
    return f"e.g. call_id {task!r} with metric {parameter!r}"


# Step types removed in version 3, with their replacement and, for steps that had a
# default task list, the step_id the step had by default.
_REMOVED_STEP_TYPES: dict[str, tuple[str, str | None]] = {
    "OneQubitCheck": ("OneQubit", "one_qubit_check"),
    "OneQubitFineTune": ("OneQubit", "one_qubit_fine_tune"),
    "CustomOneQubit": ("OneQubit", None),
    "TwoQubitCalibration": ("TwoQubit", "two_qubit_calibration"),
    "CustomTwoQubit": ("TwoQubit", None),
}
REMOVED_STEP_TYPES: frozenset[str] = frozenset(_REMOVED_STEP_TYPES)
"""Step types of earlier spec versions that version 3 rejects."""

# Step fields that a later QDash renamed within version 4: former name -> current name.
_RENAMED_STEP_FIELDS: dict[str, str] = {
    "scheduler": "target_planner",
    "scheduler_options": "target_planner_options",
}
_RENAMED_FIELD_STEP_TYPES = frozenset({"BringUp", "OneQubit", "TwoQubit"})

SPEC_V3_CHANGES = (
    "Calibration spec version 3 replaces OneQubitCheck, OneQubitFineTune and CustomOneQubit "
    "with OneQubit, and TwoQubitCalibration and CustomTwoQubit with TwoQubit. A OneQubit or "
    "TwoQubit step runs exactly the tasks it lists and has no default task list, so pass "
    "explicit tasks, and name it with step_id, "
    'which replaces step_name. Replace configure=true with a {"name": "Configure"} call '
    "first in tasks. OneQubit derives no step-level metrics: a FilterByMetric that read one "
    "sets call_id and an output parameter of that call, e.g. call_id "
    '"X90InterleavedRandomizedBenchmarking" with metric "x90_gate_fidelity". A filter '
    "without step reads the latest earlier OneQubit or BringUp step. Set spec_version to "
    f"{SPEC_VERSION} and resubmit; QDash does not convert older specs."
)

_V4_CHANGES = (
    "Calibration spec version 4 decides FilterByStatus and FilterByMetric qubit by qubit: a "
    "qubit that passes goes on to the later steps without waiting for the others. Add a "
    '{"type": "Barrier"} step where every target must finish first. execution_mode no longer '
    "orders targets, scheduling_policy does: replace parallel_by_mux with scheduling_policy "
    "mux_first and sequential with serial. Replace parallel_by_round with a planner that runs "
    "strict rounds, target_planner qubex-checkerboard (qubex-local-slot for BringUp) with "
    'target_planner_options {"strict_rounds": true}, or with your own rounds; scheduling_policy round '
    "is another order, which makes every target finish a call before any starts the next."
)
SPEC_V4_CHANGES = (
    f"{_V4_CHANGES} Set spec_version to {SPEC_VERSION} and resubmit; QDash does not convert "
    "older specs."
)

SPEC_FIELD_CHANGES = (
    "A BringUp, OneQubit or TwoQubit step names its target planner in target_planner, which "
    "replaces scheduler, and passes its settings in target_planner_options, which replaces "
    "scheduler_options. Rename them and resubmit; QDash does not convert specs."
)


def spec_changes(spec: Mapping[str, Any]) -> str:
    """Every change between ``spec``'s version and the current one."""
    version = spec.get("spec_version")
    if version == 3:
        return SPEC_V4_CHANGES
    if version == SPEC_VERSION and not _has_removed_step(spec):
        return SPEC_FIELD_CHANGES
    return f"{_V4_CHANGES} {SPEC_V3_CHANGES}"


def _has_removed_step(spec: Mapping[str, Any]) -> bool:
    steps = spec.get("steps")
    return isinstance(steps, list) and any(
        isinstance(step, Mapping)
        and isinstance(step_type := step.get("type"), str)
        and step_type in _REMOVED_STEP_TYPES
        for step in steps
    )


class UnsupportedCalibrationSpecError(ValueError):
    """A spec of an earlier version, or one using step types or fields removed since.

    ``problems`` holds ``(path, message)`` pairs; the message of the error also gives
    ``changes``, those made since the spec's version (see :func:`spec_changes`), since QDash
    does not convert specs.
    """

    def __init__(self, problems: list[tuple[str, str]], changes: str) -> None:
        self.problems = problems
        details = "; ".join(f"{path}: {message}" for path, message in problems)
        super().__init__(f"{details}. {changes}")


def _removed_step_problem(step_type: str, step: Mapping[str, Any]) -> str:
    replacement, default_id = _REMOVED_STEP_TYPES[step_type]
    changes = [f"replace type {step_type!r} with {replacement!r}"]
    if "step_name" in step:
        changes.append(f"rename step_name to step_id ({step['step_name']!r})")
    elif default_id is not None and "step_id" not in step:
        changes.append(f"set step_id {default_id!r} if a filter or reader refers to it")
    if "tasks" not in step:
        changes.append(f"list explicit tasks, since {replacement!r} has no default tasks")
    if step.get("configure") is True:
        changes.append('replace configure=true with a {"name": "Configure"} call first in tasks')
    elif "configure" in step:
        changes.append("remove configure")
    return f"step type {step_type!r} was removed in spec_version 3; " + ", ".join(changes)


def legacy_spec_problems(spec: Mapping[str, Any]) -> list[tuple[str, str]]:
    """What keeps an older spec from being a version 4 spec, as (path, message) pairs.

    Empty for a spec that states version 4 and uses no removed step type and no renamed
    step field; such a spec may still be invalid for other reasons, which validation reports.
    """
    problems: list[tuple[str, str]] = []
    version = spec.get("spec_version", 1)
    if version != SPEC_VERSION:
        problems.append(
            (
                "spec_version",
                (
                    f"spec_version {version!r} is no longer accepted; this QDash reads "
                    f"spec_version {SPEC_VERSION}"
                ),
            )
        )
    steps = spec.get("steps")
    if not isinstance(steps, list):
        return problems
    for index, step in enumerate(steps):
        if not isinstance(step, Mapping):
            continue
        where = f"steps[{index}]"
        # Values that are not strings are left to field validation to report.
        step_type, metric = step.get("type"), step.get("metric")
        if not isinstance(step_type, str):
            continue
        if step_type in _REMOVED_STEP_TYPES:
            problems.append((where, _removed_step_problem(step_type, step)))
        elif step_type in _RENAMED_FIELD_STEP_TYPES:
            problems.extend(
                (f"{where}.{former}", f"{former} was renamed; use {current}")
                for former, current in _RENAMED_STEP_FIELDS.items()
                if former in step
            )
        elif (
            step_type == "FilterByMetric"
            and "call_id" not in step
            and isinstance(metric, str)
            and metric in FORMER_ONE_QUBIT_METRICS
            and version not in (3, SPEC_VERSION)
        ):
            problems.append(
                (
                    where,
                    (
                        f"metric {metric!r} was a step-level metric of a removed one-qubit "
                        f"step; set call_id and an output parameter, {_metric_hint(metric)}"
                    ),
                )
            )
    return problems


def check_spec_version(spec: Mapping[str, Any]) -> None:
    """Raise :class:`UnsupportedCalibrationSpecError` for a spec QDash no longer reads.

    Older specs are not converted; the error names each change the spec needs.
    """
    if problems := legacy_spec_problems(spec):
        raise UnsupportedCalibrationSpecError(problems, spec_changes(spec))
