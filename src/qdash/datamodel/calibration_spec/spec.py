"""The calibration spec model, step-chain validation, and spec warnings."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from pydantic.json_schema import SkipJsonSchema  # noqa: TC002 - pydantic resolves it at runtime

from qdash.datamodel.calibration_spec.catalog import (
    INITIAL_CONTEXT_KEYS,
    STEP_CATALOG,
    step_calls,
    step_id,
    step_name,
    step_provides,
)
from qdash.datamodel.calibration_spec.defaults import CONFIGURE_ALL_CALL, SPEC_VERSION
from qdash.datamodel.calibration_spec.legacy import (
    UnsupportedCalibrationSpecError,
    _metric_hint,
    legacy_spec_problems,
)
from qdash.datamodel.calibration_spec.steps import (
    CalibrationSpecStep,
    ConfigureAllStep,
    FilterByMetricStep,
    FilterByStatusStep,
)
from qdash.datamodel.calibration_spec.targets import (
    CalibrationSpecTargets,  # noqa: TC001 - Pydantic field
)
from qdash.datamodel.task_call import TaskCall, TaskSettings, calls_json, plan_digest

if TYPE_CHECKING:
    from pydantic.config import JsonDict

    from qdash.datamodel.task_settings import TaskParametersDict

_RUN_NAME_PATTERN = r"^[A-Za-z][A-Za-z0-9_-]{0,63}$"


def _without_default(schema: JsonDict) -> None:
    """Leave the ``None`` default of an optional field out of its JSON schema."""
    schema.pop("default", None)


class CalibrationSpec(BaseModel):
    """A complete, runnable calibration: targets, ordered steps, and task settings."""

    model_config = ConfigDict(extra="forbid")

    spec_version: Literal[3] = Field(
        description=(
            "Spec format version. Older versions are rejected with a description of the "
            "changes; QDash does not convert them."
        ),
    )
    # Optional and omitted from dumps when unset: an unnamed run names each step's
    # execution after the step alone, while a given name prefixes them. The schema
    # shows an optional string, not a nullable one with a default.
    name: Annotated[str, StringConstraints(pattern=_RUN_NAME_PATTERN)] | SkipJsonSchema[None] = (
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Optional display name of the run. Each step's execution is named "
                "<name>_<step name> when given, and after the step alone when omitted."
            ),
            json_schema_extra=_without_default,
        )
    )
    targets: CalibrationSpecTargets
    steps: list[CalibrationSpecStep] = Field(min_length=1, max_length=32)
    # Deprecated in the schema only: pydantic's ``deprecated=`` would also warn on
    # every attribute read inside QDash. Validation reports it through
    # calibration_spec_warnings instead.
    # Plain defaults, unlike default_factory, appear in the JSON schema, so generated clients
    # treat these fields as optional rather than nullable.
    task_parameters: dict[str, TaskSettings] = Field(
        default={},
        description=(
            "Deprecated: set run, input and update_calibration_parameters on each "
            "task call instead. Common per-task defaults keyed by task name; every "
            "call of the task starts from them and a call's own settings take "
            "precedence. Still accepted and applied."
        ),
        json_schema_extra={"deprecated": True},
    )
    default_run_parameters: dict[str, Any] = Field(
        default={},
        description="Run parameters applied to every task, e.g. shots or interval.",
    )
    tags: list[str] = Field(default=[], max_length=16)

    @model_validator(mode="before")
    @classmethod
    def _current_version(cls, data: Any) -> Any:
        """Reject an older spec with the changes it needs, before field validation."""
        if isinstance(data, Mapping):
            problems = legacy_spec_problems(data)
            if problems:
                raise ValueError(str(UnsupportedCalibrationSpecError(problems)))
        return data

    @model_validator(mode="after")
    def _structure(self) -> CalibrationSpec:
        errors = validate_step_chain(self.steps)
        if errors:
            raise ValueError("; ".join(errors))
        return self

    def all_calls(self) -> list[tuple[CalibrationSpecStep, TaskCall]]:
        """Every (step, call) the spec runs per target, in order."""
        return [(step, call) for step in self.steps for call in step_calls(step)]

    def all_tasks(self) -> list[str]:
        """Every task name the spec runs, in order, with repeats."""
        return [call.name for _, call in self.all_calls()]

    def canonical_task_parameters(self) -> TaskParametersDict:
        """``task_parameters`` in the canonical entry form the worker merges."""
        return {name: settings.settings() for name, settings in self.task_parameters.items()}

    def plan(self) -> dict[str, Any]:
        """The validated plan: step ids, types and resolved calls, for history."""
        return {
            "spec_version": SPEC_VERSION,
            "name": self.name,
            "steps": [
                {
                    "index": index,
                    "step_id": step_id(step),
                    "name": step_name(step),
                    "type": step.type,
                    "kind": STEP_CATALOG[step.type].kind,
                    "calls": calls_json(step_calls(step)),
                }
                for index, step in enumerate(self.steps, start=1)
            ],
        }

    def plan_digest(self) -> str:
        """A stable version identifier of the full spec, as validated."""
        return plan_digest(self.model_dump(mode="json"))


def _reference_errors(
    index: int,
    step: FilterByStatusStep | FilterByMetricStep,
    earlier: Mapping[str, CalibrationSpecStep],
    latest_one_qubit: str | None,
) -> list[str]:
    """Problems with the step or call a filter reads; empty when it resolves."""
    label = f"step {index} ({step.type})"
    if step.step is None:
        if latest_one_qubit is None:
            return [
                (
                    f"{label} reads the latest earlier OneQubit or BringUp step, but none runs "
                    "before it; add one before the filter or set step"
                )
            ]
        source_id = latest_one_qubit
        source = f"the latest earlier one-qubit step {source_id!r}"
    else:
        source_id = step.step
        source = f"step {source_id!r}"
    target = earlier.get(source_id)
    if target is None:
        known = ", ".join(sorted(earlier)) or "none"
        return [f"{label} references step {source_id!r}, which is not an earlier step ({known})"]
    entry = STEP_CATALOG[target.type]
    if not entry.one_qubit_result:
        return [f"{label} references step {source_id!r}, a {target.type} without qubit results"]
    if step.call_id is not None:
        call_ids = [call.resolved_call_id for call in step_calls(target)]
        if step.call_id not in call_ids:
            return [
                (
                    f"{label} references call {step.call_id!r}, which {source} does not "
                    f"run ({', '.join(call_ids)})"
                )
            ]
        return []
    if isinstance(step, FilterByMetricStep) and step.metric not in entry.step_metrics:
        derived = ", ".join(entry.step_metrics) or "none"
        return [
            (
                f"{label} reads metric {step.metric!r} from {source}, a {target.type} whose "
                f"step-level metrics are {derived}; set call_id to read an output parameter of "
                f"one of its calls, {_metric_hint(step.metric)}"
            )
        ]
    return []


def validate_step_chain(steps: Sequence[CalibrationSpecStep]) -> list[str]:
    """Check step order the way ``StepSequence._validate`` does, plus identity rules.

    A filter reads the step it names, or the latest OneQubit or BringUp step before it,
    so that step must run earlier, and a referenced call must be one of its calls.
    Calibration step ids must be unique. Returns human-readable problems; empty means
    sound.
    """
    errors: list[str] = []
    available: set[str] = set(INITIAL_CONTEXT_KEYS)
    seen_ids: dict[str, int] = {}
    earlier: dict[str, CalibrationSpecStep] = {}
    latest_one_qubit: str | None = None
    for index, step in enumerate(steps, start=1):
        entry = STEP_CATALOG[step.type]
        if isinstance(step, FilterByStatusStep | FilterByMetricStep):
            errors.extend(_reference_errors(index, step, earlier, latest_one_qubit))
        elif entry.requires and not (entry.requires & available):
            wanted = " or ".join(sorted(entry.requires))
            errors.append(
                f"step {index} ({step.type}) needs {wanted} from an earlier step, "
                f"but only {', '.join(sorted(available))} are available"
            )
        own_id = step_id(step)
        if own_id is not None and own_id != "":
            if own_id in seen_ids:
                errors.append(
                    f"step {index} ({step.type}) reuses step_id {own_id!r} of step "
                    f"{seen_ids[own_id]}; set a unique step_id on repeated steps"
                )
            else:
                seen_ids[own_id] = index
                earlier[own_id] = step
                if entry.one_qubit_result:
                    latest_one_qubit = own_id
        available |= step_provides(step)
    return errors


def calibration_spec_warnings(spec: CalibrationSpec) -> list[tuple[str, str]]:
    """Valid but probably unintended or deprecated choices, as (path, message) pairs.

    A non-empty ``task_parameters`` is deprecated in favor of settings on each call.

    A ``run.mux_ids`` for ConfigureAll, on a step's call or in ``task_parameters``,
    is replaced by the step's MUXes at run time, so it has no effect.
    """
    found: list[tuple[str, str]] = []
    if spec.task_parameters:
        found.append(
            (
                "task_parameters",
                (
                    "task_parameters is deprecated; it still applies, but set run, input and "
                    "update_calibration_parameters on each call of "
                    f"{', '.join(sorted(spec.task_parameters))} instead "
                    "(default_run_parameters for run values every task shares)"
                ),
            )
        )
    found.extend(_ignored_mux_ids_warnings(spec))
    return found


def _ignored_mux_ids_warnings(spec: CalibrationSpec) -> list[tuple[str, str]]:
    """Warnings for ConfigureAll ``run.mux_ids`` values that the step replaces."""
    message = (
        "ConfigureAll runs on the step's mux_ids, or the targets' MUXes when unset, "
        "and replaces this value; set mux_ids on the ConfigureAll step instead"
    )
    found: list[tuple[str, str]] = []
    defaults = spec.task_parameters.get(CONFIGURE_ALL_CALL.name)
    has_configure_all = any(isinstance(step, ConfigureAllStep) for step in spec.steps)
    if has_configure_all and defaults is not None and "mux_ids" in (defaults.run or {}):
        found.append((f"task_parameters.{CONFIGURE_ALL_CALL.name}.run.mux_ids", message))
    return found + [
        (f"steps[{index}].call.run.mux_ids", message)
        for index, step in enumerate(spec.steps)
        if isinstance(step, ConfigureAllStep) and "mux_ids" in ((step.call and step.call.run) or {})
    ]


def calibration_spec_json_schema() -> dict[str, Any]:
    """JSON schema of the spec, for tool definitions and the catalog endpoint."""
    return CalibrationSpec.model_json_schema()
