"""The calibration spec model, step-chain validation, and spec warnings."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from pydantic.json_schema import SkipJsonSchema  # noqa: TC002 - pydantic resolves it at runtime

from qdash.datamodel.calibration_spec.catalog import (
    STEP_CATALOG,
    step_calls,
    step_id,
    step_name,
)
from qdash.datamodel.calibration_spec.chain import (
    FilterReference,
    StepChainItem,
    StepChainProblem,
    check_step_chain,
)
from qdash.datamodel.calibration_spec.defaults import CONFIGURE_ALL_CALL, SPEC_VERSION
from qdash.datamodel.calibration_spec.legacy import (
    UnsupportedCalibrationSpecError,
    _metric_hint,
    legacy_spec_problems,
    spec_changes,
)
from qdash.datamodel.calibration_spec.steps import (
    CalibrationSpecStep,
    ConfigureAllStep,
    FilterByMetricStep,
    FilterByStatusStep,
    OneQubitStep,
    TwoQubitStep,
)
from qdash.datamodel.calibration_spec.targets import (
    CalibrationSpecTargets,  # noqa: TC001 - Pydantic field
)
from qdash.datamodel.task_call import TaskCall, TaskSettings, calls_json, plan_digest

if TYPE_CHECKING:
    from pydantic.config import JsonDict

    from qdash.datamodel.calibration_spec.graph import LogicalWorkflowGraph
    from qdash.datamodel.task_settings import TaskParametersDict

_RUN_NAME_PATTERN = r"^[A-Za-z][A-Za-z0-9_-]{0,63}$"


def _without_default(schema: JsonDict) -> None:
    """Leave the ``None`` default of an optional field out of its JSON schema."""
    schema.pop("default", None)


class CalibrationSpec(BaseModel):
    """A complete, runnable calibration: targets, ordered steps, and task settings."""

    model_config = ConfigDict(extra="forbid")

    spec_version: Literal[4] = Field(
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
                raise ValueError(str(UnsupportedCalibrationSpecError(problems, spec_changes(data))))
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

    def logical_graph(self) -> LogicalWorkflowGraph:
        """The spec's steps as a logical workflow graph (see :mod:`.graph`)."""
        from qdash.datamodel.calibration_spec.graph import build_logical_workflow_graph

        return build_logical_workflow_graph(self)


def step_chain_item(step: CalibrationSpecStep) -> StepChainItem:
    """``step`` as the shared step-chain check sees it (see :mod:`.chain`)."""
    entry = STEP_CATALOG[step.type]
    reference = None
    if isinstance(step, FilterByStatusStep | FilterByMetricStep):
        metric = step.metric if isinstance(step, FilterByMetricStep) else None
        reference = FilterReference(step.step, step.call_id, metric)
    return StepChainItem(
        type=step.type,
        name=step_name(step),
        step_id=step_id(step),
        requires=entry.requires,
        provides=entry.provides,
        one_qubit_result=entry.one_qubit_result,
        call_ids=tuple(call.resolved_call_id for call in step_calls(step)),
        step_metrics=entry.step_metrics,
        reference=reference,
        targets_from=step.targets_from if isinstance(step, TwoQubitStep) else None,
        manual_rounds=isinstance(step, OneQubitStep | TwoQubitStep)
        and step.execution_mode == "manual",
    )


def validate_step_chain(steps: Sequence[CalibrationSpecStep]) -> list[str]:
    """Check step order with the worker's rules (:func:`.chain.check_step_chain`).

    A filter reads the step it names, or the latest OneQubit or BringUp step before it,
    so that step must run earlier, and a referenced call must be one of its calls.
    Step ids must be unique. A barrier may stand anywhere. Returns human-readable problems; empty means
    sound.
    """
    check = check_step_chain([step_chain_item(step) for step in steps])
    return [step_chain_error(problem) for problem in check.problems]


def step_chain_error(problem: StepChainProblem) -> str:
    """``problem`` worded for a spec author, naming steps by position and type."""
    item, source = problem.item, problem.source
    label = f"step {problem.index} ({item.type})"
    reference = item.reference or FilterReference()
    if reference.step is None:
        read = f"the latest earlier one-qubit step {problem.source_id!r}"
    else:
        read = f"step {problem.source_id!r}"
    kind = source.type if source is not None else "step"
    match problem.kind:
        case "missing_requires":
            wanted = ", ".join(sorted(problem.missing))
            return (
                f"{label} needs {wanted} from an earlier step, "
                f"but only {', '.join(sorted(problem.available))} are available"
            )
        case "no_one_qubit_source":
            return (
                f"{label} reads the latest earlier OneQubit or BringUp step, but none runs "
                "before it; add one before the filter or set step"
            )
        case "unknown_step":
            known = ", ".join(sorted(problem.earlier)) or "none"
            return (
                f"{label} references step {problem.source_id!r}, which is not an earlier "
                f"step ({known})"
            )
        case "no_qubit_result":
            return f"{label} references step {problem.source_id!r}, a {kind} without qubit results"
        case "unknown_call":
            calls = ", ".join(source.call_ids) if source is not None else ""
            return (
                f"{label} references call {reference.call_id!r}, which {read} does not "
                f"run ({calls})"
            )
        case "no_step_metric":
            metrics = ", ".join(source.step_metrics) if source is not None else ""
            metric = reference.metric or ""
            return (
                f"{label} reads metric {metric!r} from {read}, a {kind} whose "
                f"step-level metrics are {metrics or 'none'}; set call_id to read an output "
                f"parameter of one of its calls, {_metric_hint(metric)}"
            )
        case "invalid_step_id":
            return (
                f"{label} has step_id {item.step_id!r}; a step_id starts with a lowercase "
                "letter and uses lowercase letters, digits and underscores (at most 64)"
            )
        case "duplicate_step_id":
            return (
                f"{label} reuses step_id {item.step_id!r} of step {problem.first_index}; "
                "set a unique step_id on repeated steps"
            )
        case "invalid_targets_from":
            if source is None:
                known = ", ".join(problem.earlier) or "none"
                return (
                    f"{label} has targets_from {problem.source_id!r}, which is not an earlier "
                    f"step ({known})"
                )
            if source.type == item.type:
                return (
                    f"{label} has targets_from {problem.source_id!r}, which runs manual rounds "
                    "and so plans no couplings to reuse; list the rounds on this step too"
                )
            return (
                f"{label} has targets_from {problem.source_id!r}, a {source.type} step; it "
                f"reuses the couplings of an earlier {item.type} step"
            )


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
