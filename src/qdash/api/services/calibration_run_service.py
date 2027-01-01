"""Validation of declarative calibration specs against a project.

The spec's shape and step order are checked by ``CalibrationSpec``
itself. This service adds what only the API knows: the chip's qubits, the
backend's task list and each task's type, and the project's task definitions.
Every finding is reported as a problem with a path, so an agent can fix the
spec rather than guess from a 422.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from qdash.api.lib.backend_manifest import get_backend_manifest
from qdash.api.schemas.calibration_run import (
    CalibrationCatalogResponse,
    CalibrationSpecProblem,
    CalibrationStepTypeInfo,
    ResolvedCalibrationStep,
    ResolvedCalibrationTargets,
    ResolvedStepReference,
    ResolvedTaskCall,
    ResolvedTaskCallSettings,
    ValidateCalibrationSpecResponse,
)
from qdash.api.services.calibration_run_preflight import (
    batch_input_problems,
    build_preflight_context,
    cached_qubit_data,
    input_parameter_problems,
    preflight_task_from_info,
    prerequisite_problems,
    run_parameter_problems,
)
from qdash.api.services.manual_round_checks import (
    ChipRoundModel,
    check_rounds,
    load_chip_round_model,
)
from qdash.common.config.plugins import (
    get_available_backends,
    get_default_backend,
)
from qdash.common.manual_rounds import mux_target_qids
from qdash.common.mux_mapping import (
    MuxMappingError,
    canonical_qid,
    resolve_topology_mux_mapping,
)
from qdash.datamodel.calibration_spec import (
    SPEC_VERSION,
    STEP_CATALOG,
    CalibrationSpec,
    CalibrationSpecStep,
    ConfigureAllStep,
    FilterByMetricStep,
    FilterByStatusStep,
    calibration_spec_json_schema,
    calibration_spec_warnings,
    legacy_spec_problems,
    spec_changes,
    step_calls,
    step_continue_on_failure,
    step_id,
    step_manual_rounds,
    step_name,
)
from qdash.datamodel.one_qubit_execution_mode import ONE_QUBIT_STEP_EXECUTION_MODES
from qdash.datamodel.two_qubit_execution_mode import TWO_QUBIT_EXECUTION_MODES
from qdash.repository.chip import MongoChipRepository

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from qdash.api.schemas.task_file import TaskInfo
    from qdash.datamodel.chip import ChipModel
    from qdash.plugin_sdk import TaskDocumentation
    from qdash.repository.task_definition import MongoTaskDefinitionRepository

logger = logging.getLogger(__name__)


def _problem(path: str, message: str) -> CalibrationSpecProblem:
    return CalibrationSpecProblem(path=path, message=message)


def _pydantic_problems(error: ValidationError) -> list[CalibrationSpecProblem]:
    problems: list[CalibrationSpecProblem] = []
    for item in error.errors():
        parts: list[str] = []
        for loc in item["loc"]:
            if isinstance(loc, int):
                parts[-1:] = [f"{parts[-1]}[{loc}]"] if parts else [f"[{loc}]"]
            else:
                parts.append(str(loc))
        # Discriminated unions add the chosen tag as a location segment; drop it.
        path = ".".join(part for part in parts if part not in STEP_CATALOG) or "spec"
        message = item["msg"]
        message = message.removeprefix("Value error, ")
        problems.append(_problem(path, message))
    return problems


def _describe_ids(ids: list[int]) -> str:
    """Compact ``0-11`` or ``0, 2, 5`` description of sorted MUX IDs."""
    if not ids:
        return "none"
    # Sorted and unique, so a span equal to the count is contiguous. Comparing
    # with a range would allocate every ID between sparse MUX IDs.
    if ids[-1] - ids[0] + 1 == len(ids):
        return f"{ids[0]}-{ids[-1]}" if len(ids) > 1 else str(ids[0])
    shown = ", ".join(str(mux_id) for mux_id in ids[:16])
    return shown if len(ids) <= 16 else f"{shown}, ..."


def _default_chip_round_model(
    project_id: str, chip_id: str, backend: str | None = None
) -> ChipRoundModel:
    return load_chip_round_model(
        project_id, chip_id, MongoChipRepository().get_coupling_ids, backend=backend
    )


def _enabled_task_names(backend: str) -> list[str]:
    """The tasks ``backend`` exposes: its ``plugins.yaml`` list, or every task it defines."""
    from qdash.api.services.task_file_service import TaskFileService

    return TaskFileService().enabled_task_names(backend)


class CalibrationRunService:
    """Resolve and validate calibration specs for one project."""

    def __init__(
        self,
        task_definition_repository: MongoTaskDefinitionRepository,
        *,
        default_backend: Callable[[], str] = get_default_backend,
        available_backends: Callable[[], list[str]] = get_available_backends,
        backend_tasks: Callable[[str], list[str]] = _enabled_task_names,
        task_catalog: Callable[[str], Mapping[str, TaskInfo]] | None = None,
        qubit_data: Callable[[str, str, str], Mapping[str, Any]] | None = None,
        source_run_parameters: Callable[[str, str], Mapping[str, Any] | None] | None = None,
        chip_round_model: Callable[[str, str], ChipRoundModel] | None = None,
    ) -> None:
        """Create the service.

        Args:
            task_definition_repository: Project task definitions (names and types).
            default_backend: The backend to validate against when none is named.
            available_backends: The backends a spec may name.
            backend_tasks: Task names a backend enables.
            task_catalog: backend -> task metadata by name, for the preflight
                checks. When None, the preflight checks are skipped. A LookupError
                from it makes the spec invalid: the preflight fails closed rather
                than pass a spec it could not check.
            qubit_data: (project_id, chip_id, qid) -> the qubit's calibration data.
            source_run_parameters: (project_id, task_id) -> run parameters recorded
                on that task result, or None when the task is unknown.
            chip_round_model: (project_id, chip_id) -> the wiring and coupling IDs
                that manual rounds are checked against. Defaults to reading the
                chip's wiring.yaml, from the configuration tree of the backend being
                validated, and its coupling documents.
        """
        self._task_definitions = task_definition_repository
        self._default_backend = default_backend
        self._available_backends = available_backends
        self._backend_tasks = backend_tasks
        self._task_catalog = task_catalog
        self._qubit_data = qubit_data
        self._source_run_parameters = source_run_parameters
        self._custom_chip_round_model = chip_round_model

    def _chip_round_model(
        self, project_id: str, chip_id: str, backend: str | None = None
    ) -> ChipRoundModel:
        if self._custom_chip_round_model is not None:
            return self._custom_chip_round_model(project_id, chip_id)
        return _default_chip_round_model(project_id, chip_id, backend)

    # ------------------------------------------------------------------ catalog

    def resolve_backend(
        self, backend_name: str | None
    ) -> tuple[str, CalibrationSpecProblem | None]:
        """The backend to validate against, or a problem when it is unknown."""
        name = (backend_name or self._default_backend()).strip()
        if name not in self._available_backends():
            return name, _problem("backend_name", f"unknown backend {name!r}")
        return name, None

    def task_types(self, project_id: str, backend_name: str) -> dict[str, str]:
        """task name -> task_type for the tasks this backend exposes.

        Task types come from the project's task definitions; a task enabled in
        the backend config but missing a definition is typed "unknown" and
        reported when a step needs its type.
        """
        enabled = set(self._backend_tasks(backend_name))
        types: dict[str, str] = {}
        for definition in self._task_definitions.list_by_project(project_id, backend_name):
            name = definition.get("name")
            if name in enabled:
                types[name] = str(definition.get("task_type") or "unknown")
        for name in enabled:
            types.setdefault(name, "unknown")
        return types

    def catalog(self, project_id: str, backend_name: str | None) -> CalibrationCatalogResponse:
        """Step types, task names, and the spec schema for writing a spec."""
        backend, _ = self.resolve_backend(backend_name)
        task_types = self.task_types(project_id, backend)
        by_type: dict[str, list[str]] = {}
        for name, task_type in sorted(task_types.items()):
            by_type.setdefault(task_type, []).append(name)
        return CalibrationCatalogResponse(
            backend_name=backend,
            step_types=[
                CalibrationStepTypeInfo(
                    type=entry.type,
                    kind=entry.kind,
                    description=entry.description,
                    requires=sorted(entry.requires),
                    provides=sorted(entry.provides),
                    task_scope=entry.task_scope,
                    default_step_id=entry.name if entry.kind == "calibration" else None,
                    default_tasks=list(entry.default_tasks),
                    step_metrics=list(entry.step_metrics),
                )
                for entry in STEP_CATALOG.values()
            ],
            one_qubit_execution_modes=list(ONE_QUBIT_STEP_EXECUTION_MODES),
            two_qubit_execution_modes=list(TWO_QUBIT_EXECUTION_MODES),
            tasks=by_type,
            task_documentation=self._task_documentation(backend, task_types),
            spec_version=SPEC_VERSION,
            spec_schema=calibration_spec_json_schema(),
        )

    def _task_documentation(
        self, backend: str, task_names: Iterable[str]
    ) -> dict[str, TaskDocumentation]:
        """Declared documentation of the listed tasks, from the task catalog.

        Documentation is guidance only, so an unavailable catalog leaves it empty
        rather than failing the catalog.
        """
        if self._task_catalog is None:
            return {}
        try:
            catalog = self._task_catalog(backend)
        except LookupError as exc:
            logger.warning("Task documentation unavailable for backend %s: %s", backend, exc)
            return {}
        documentation: dict[str, TaskDocumentation] = {}
        for name in sorted(task_names):
            info = catalog.get(name)
            if info is not None and info.documentation is not None:
                documentation[name] = info.documentation
        return documentation

    # --------------------------------------------------------------- validation

    def validate(
        self,
        *,
        project_id: str,
        chip_id: str,
        spec: dict[str, Any],
        backend_name: str | None,
    ) -> ValidateCalibrationSpecResponse:
        """Check a spec against the project. Never raises for a bad spec."""
        backend, backend_problem = self.resolve_backend(backend_name)
        problems: list[CalibrationSpecProblem] = [backend_problem] if backend_problem else []

        legacy = legacy_spec_problems(spec)
        if legacy:
            version = spec.get("spec_version", 1)
            return self._reject_legacy_spec(version, legacy, spec_changes(spec), backend, problems)

        try:
            parsed = CalibrationSpec.model_validate(spec)
        except ValidationError as error:
            problems.extend(_pydantic_problems(error))
            return ValidateCalibrationSpecResponse(
                valid=False,
                problems=problems,
                backend_name=backend,
                spec_version=SPEC_VERSION,
            )

        targets, target_qids = self._validate_targets(project_id, chip_id, parsed, problems)
        if not backend_problem:
            self._validate_backend_mux_layout(project_id, chip_id, backend, problems)
            self._validate_tasks(project_id, backend, parsed, problems)
        self._validate_task_parameters(parsed, problems)
        round_warnings = self._validate_manual_rounds(
            project_id, chip_id, parsed, problems, backend=backend
        )
        if not backend_problem:
            self._preflight(project_id, chip_id, backend, parsed, target_qids, problems)

        defaults = parsed.canonical_task_parameters()
        steps = [
            self._resolved_step(index, step, defaults) for index, step in enumerate(parsed.steps, 1)
        ]
        return ValidateCalibrationSpecResponse(
            valid=not problems,
            problems=problems,
            warnings=[
                _problem(path, message) for path, message in calibration_spec_warnings(parsed)
            ]
            + round_warnings,
            backend_name=backend,
            spec_version=SPEC_VERSION,
            spec=parsed.model_dump(mode="json", exclude_none=True),
            plan_digest=parsed.plan_digest(),
            targets=targets,
            steps=steps,
            # ConfigureAll runs once for its MUXes, not once per target.
            task_run_count=sum(
                len(step_calls(step))
                for step in parsed.steps
                if not isinstance(step, ConfigureAllStep)
            ),
        )

    def initial_target_qids(
        self,
        project_id: str,
        chip_id: str,
        spec: CalibrationSpec,
        backend: str | None = None,
    ) -> tuple[list[str] | None, CalibrationSpecProblem | None]:
        """The qubits a run of ``spec`` starts from, as the worker resolves its targets.

        Qubit and pair targets name them. MUX targets are expanded with the chip's MUX
        mapping and wiring, as ``MuxTargets`` does on the worker; when that data cannot be
        read the expansion is a problem, never a guess. On a chip with a topology, a
        selected MUX without a wiring row is a problem too, as the worker refuses it; a
        chip without a topology skips unwired MUXes, as the worker does. A resolved qubit
        without a qubit record on the chip is a problem: the worker would schedule it, and
        dropping it would run fewer qubits than were reviewed.
        """
        targets = spec.targets
        if targets.qids is not None and len(targets.qids) > 0:
            return list(targets.qids), None
        if targets.pairs is not None and len(targets.pairs) > 0:
            return targets.pair_qids(), None
        model = self._chip_round_model(project_id, chip_id, backend)
        if model.mapping_error is not None:
            return None, _problem("targets.mux_ids", model.mapping_error)
        if model.wiring is None:
            reason = model.wiring_error or f"the wiring of chip {chip_id!r} could not be read"
            return None, _problem(
                "targets.mux_ids", f"the MUX targets could not be expanded to qubits: {reason}"
            )
        qids = mux_target_qids(
            targets.mux_ids or [], targets.exclude_qids, model.wiring, model.mux_mapping
        )
        if not qids:
            return None, _problem("targets.mux_ids", "the MUX targets select no qubit")
        mapping = model.mux_mapping
        if mapping is not None and not mapping.unbounded:
            # The worker's scheduler refuses a topology MUX with selected qubits but no
            # wiring row; a chip without a topology keeps skipping unwired MUXes instead.
            wired = {entry["mux"] for entry in model.wiring}
            unwired = sorted(
                {
                    mux
                    for qid in qids
                    if (mux := mapping.find_mux(qid)) is not None and mux not in wired
                }
            )
            if unwired:
                return None, _problem(
                    "targets.mux_ids",
                    f"MUXes {unwired} of the chip topology have no row in the wiring of chip "
                    f"{chip_id}; add them to wiring.yaml or leave them out of the targets",
                )
        recorded = {
            canonical_qid(qid) for qid in MongoChipRepository().get_qubit_ids(project_id, chip_id)
        }
        missing = [qid for qid in qids if canonical_qid(qid) not in recorded]
        if missing:
            return None, _problem(
                "targets.mux_ids",
                f"qubits {missing} of the MUX targets have no qubit record on chip {chip_id}; "
                "add their records or list them in targets.exclude_qids",
            )
        return qids, None

    def _validate_manual_rounds(
        self,
        project_id: str,
        chip_id: str,
        spec: CalibrationSpec,
        problems: list[CalibrationSpecProblem],
        *,
        backend: str | None = None,
    ) -> list[CalibrationSpecProblem]:
        """Check manual rounds as the worker does before any target runs.

        The current qubits of a step are known while no filter has run: they
        are the spec's targets. Later steps are checked by the worker when they
        start. Returns warnings for checks that could not run.
        """
        manual = [
            (index, found)
            for index, step in enumerate(spec.steps)
            if (found := step_manual_rounds(step)) is not None
        ]
        if not manual:
            return []
        model = self._chip_round_model(project_id, chip_id, backend)
        targets = spec.targets
        initial: list[str] | None
        if targets.qids is not None and len(targets.qids) > 0:
            initial = list(targets.qids)
        elif targets.pairs is not None and len(targets.pairs) > 0:
            initial = targets.pair_qids()
        elif model.wiring is not None:
            initial = mux_target_qids(
                targets.mux_ids or [], targets.exclude_qids, model.wiring, model.mux_mapping
            )
        else:
            initial = None
        first_filter = next(
            (
                index
                for index, step in enumerate(spec.steps)
                if isinstance(step, FilterByStatusStep | FilterByMetricStep)
            ),
            len(spec.steps),
        )
        warnings: list[CalibrationSpecProblem] = []
        for index, (scope, rounds) in manual:
            candidates = initial if index < first_filter else None
            result = check_rounds(scope, rounds, model, candidates)
            path = f"steps[{index}].rounds"
            problems.extend(_problem(path, issue.describe()) for issue in result.issues)
            warnings.extend(_problem(path, reason) for reason in result.unchecked)
        return warnings

    @staticmethod
    def _reject_legacy_spec(
        version: Any,
        legacy: list[tuple[str, str]],
        changes: str,
        backend: str,
        problems: list[CalibrationSpecProblem],
    ) -> ValidateCalibrationSpecResponse:
        """An older spec, or one with removed step types, is rejected without conversion.

        Each problem names the change one part of the spec needs; a last problem at
        ``spec_version`` describes every change made since the spec's version.
        """
        problems.extend(_problem(path, message) for path, message in legacy)
        problems.append(_problem("spec_version", changes))
        return ValidateCalibrationSpecResponse(
            valid=False,
            problems=problems,
            backend_name=backend,
            spec_version=version if isinstance(version, int) else None,
        )

    @staticmethod
    def _resolved_step(
        index: int, step: CalibrationSpecStep, defaults: Mapping[str, Any]
    ) -> ResolvedCalibrationStep:
        calls = step_calls(step)
        continue_on_failure = step_continue_on_failure(step)
        reference = None
        if isinstance(step, FilterByStatusStep | FilterByMetricStep) and step.step is not None:
            reference = ResolvedStepReference(step=step.step, call_id=step.call_id)
        return ResolvedCalibrationStep(
            index=index,
            type=step.type,
            name=step_name(step),
            step_id=step_id(step),
            kind=STEP_CATALOG[step.type].kind,
            tasks=[call.name for call in calls],
            calls=[
                ResolvedTaskCall(
                    call_id=call.resolved_call_id,
                    name=call.name,
                    on_failure=call.on_failure or ("continue" if continue_on_failure else "stop"),
                    settings=ResolvedTaskCallSettings.model_validate(
                        call.effective_settings(defaults)
                    ),
                )
                for call in calls
            ],
            reference=reference,
        )

    @staticmethod
    def _step_name(step: CalibrationSpecStep) -> str:
        return step_name(step)

    @staticmethod
    def _validate_backend_mux_layout(
        project_id: str, chip_id: str, backend: str, problems: list[CalibrationSpecProblem]
    ) -> None:
        """Report a MUX layout the backend would refuse before connecting."""
        manifest = get_backend_manifest(backend)
        if manifest.mux_layout is None or manifest.mux_layout.validator is None:
            return
        chip = MongoChipRepository().find_by_id(project_id, chip_id)
        if chip is None:
            return
        try:
            mapping = resolve_topology_mux_mapping(chip.topology_id)
        except MuxMappingError:
            return  # Reported against the targets.
        errors = manifest.validate_mux_mapping(mapping)
        if errors:
            requirement = manifest.mux_layout_requirement
            problems.append(
                _problem(
                    "backend_name",
                    f"the {manifest.display_name} backend cannot drive the MUX layout of "
                    f"topology {chip.topology_id!r}: {'; '.join(errors)}"
                    + (f". {requirement}" if requirement else ""),
                )
            )

    @staticmethod
    def _validate_configure_all_mux_ids(
        spec: CalibrationSpec,
        groups: Mapping[int, Any],
        chip_id: str,
        problems: list[CalibrationSpecProblem],
    ) -> None:
        """Report a ConfigureAll step's explicit MUX IDs that the chip does not define.

        Whatever the targets, these IDs replace the targets' MUXes and reach the
        boxes as they are, so each one must be a MUX of the chip topology.
        """
        defined = _describe_ids(sorted(groups))
        for step_index, step in enumerate(spec.steps):
            if not isinstance(step, ConfigureAllStep) or step.mux_ids is None:
                continue
            for index, mux in enumerate(step.mux_ids):
                if mux not in groups:
                    problems.append(
                        _problem(
                            f"steps[{step_index}].mux_ids[{index}]",
                            f"MUX {mux} is not defined for chip {chip_id} (defined: {defined})",
                        )
                    )

    def _validate_targets(
        self,
        project_id: str,
        chip_id: str,
        spec: CalibrationSpec,
        problems: list[CalibrationSpecProblem],
    ) -> tuple[ResolvedCalibrationTargets | None, list[str]]:
        """The resolved targets, and the target qubits that exist on the chip."""
        chip = MongoChipRepository().find_by_id(project_id, chip_id)
        if chip is None:
            problems.append(_problem("chip_id", f"chip {chip_id!r} is not in this project"))
            return None, []
        known = set(MongoChipRepository().get_qubit_ids(project_id, chip_id))
        targets = spec.targets
        if targets.pairs is not None and len(targets.pairs) > 0:
            return self._validate_pair_targets(project_id, chip_id, chip, spec, known, problems)
        if targets.qids is not None and len(targets.qids) > 0:
            try:
                mapping = resolve_topology_mux_mapping(chip.topology_id)
            except MuxMappingError as exc:
                problems.append(_problem("targets.qids", str(exc)))
                return None, []
            for index, qid in enumerate(targets.qids):
                if qid not in known:
                    problems.append(
                        _problem(
                            f"targets.qids[{index}]", f"qubit {qid!r} is not on chip {chip_id}"
                        )
                    )
                elif not mapping.is_known(qid):
                    problems.append(
                        _problem(
                            f"targets.qids[{index}]",
                            f"qubit {qid!r} is not defined by topology {chip.topology_id!r}",
                        )
                    )
            self._validate_configure_all_mux_ids(
                spec,
                mapping.groups_for_qubit_count(int(chip.size)),
                chip_id,
                problems,
            )
            standalone = [qid for qid in targets.qids if mapping.is_standalone(qid)]
            for index, step in enumerate(spec.steps):
                derives_muxes = step.type == "BringUp" or (
                    isinstance(step, ConfigureAllStep) and step.mux_ids is None
                )
                if standalone and derives_muxes:
                    problems.append(
                        _problem(
                            f"steps[{index}]",
                            f"{step.type} works on whole MUXes and cannot target "
                            f"standalone qubits {standalone} (in no MUX of topology "
                            f"{chip.topology_id!r})",
                        )
                    )
            return (
                ResolvedCalibrationTargets(qids=list(targets.qids)),
                [qid for qid in targets.qids if qid in known],
            )

        try:
            mapping = resolve_topology_mux_mapping(chip.topology_id)
        except MuxMappingError as exc:
            problems.append(_problem("targets.mux_ids", str(exc)))
            return None, []
        groups = mapping.groups_for_qubit_count(int(chip.size))
        defined = _describe_ids(list(groups))
        for index, mux in enumerate(targets.mux_ids or []):
            if mux not in groups:
                problems.append(
                    _problem(
                        f"targets.mux_ids[{index}]",
                        f"MUX {mux} is not defined for chip {chip_id} (defined: {defined})",
                    )
                )
        self._validate_configure_all_mux_ids(spec, groups, chip_id, problems)
        mux_qids = [qid for mux in targets.mux_ids or [] if mux in groups for qid in groups[mux]]
        # A member of a selected MUX may be excluded without a qubit record: excluding it
        # is how a MUX with a missing record is targeted.
        members = {canonical_qid(qid) for qid in mux_qids}
        for index, qid in enumerate(targets.exclude_qids):
            if qid not in known and canonical_qid(qid) not in members:
                problems.append(
                    _problem(
                        f"targets.exclude_qids[{index}]",
                        f"qubit {qid!r} is not on chip {chip_id}",
                    )
                )
        excluded = {canonical_qid(qid) for qid in targets.exclude_qids}
        return (
            ResolvedCalibrationTargets(
                qids=[],
                mux_ids=list(targets.mux_ids or []),
                exclude_qids=list(targets.exclude_qids),
            ),
            [qid for qid in mux_qids if qid in known and canonical_qid(qid) not in excluded],
        )

    def _validate_pair_targets(
        self,
        project_id: str,
        chip_id: str,
        chip: ChipModel,
        spec: CalibrationSpec,
        known: set[str],
        problems: list[CalibrationSpecProblem],
    ) -> tuple[ResolvedCalibrationTargets | None, list[str]]:
        """Pair targets: both qubits of every pair on the chip, and each pair a coupling.

        The direction is the pair's own; a pair the chip only has the other way round is
        reported, never reversed.
        """
        targets = spec.targets
        try:
            mapping = resolve_topology_mux_mapping(chip.topology_id)
        except MuxMappingError as exc:
            problems.append(_problem("targets.pairs", str(exc)))
            return None, []
        couplings = set(MongoChipRepository().get_coupling_ids(project_id, chip_id))
        for index, (control, target) in enumerate(targets.pairs or []):
            path = f"targets.pairs[{index}]"
            missing = [qid for qid in (control, target) if qid not in known]
            if missing:
                problems.append(
                    _problem(
                        path,
                        f"qubits {missing} of pair {control}-{target} are not on chip {chip_id}",
                    )
                )
                continue
            if couplings and f"{control}-{target}" not in couplings:
                problems.append(
                    _problem(path, f"{control}-{target} is not a coupling of chip {chip_id}")
                )
        for index, step in enumerate(spec.steps):
            if step.type == "BringUp" or (
                isinstance(step, ConfigureAllStep) and step.mux_ids is None
            ):
                problems.append(
                    _problem(
                        f"steps[{index}]",
                        f"{step.type} works on whole MUXes; pair targets name no MUX, so set "
                        "MUX or qubit targets for it",
                    )
                )
        self._validate_configure_all_mux_ids(
            spec, mapping.groups_for_qubit_count(int(chip.size)), chip_id, problems
        )
        qids = targets.pair_qids()
        return (
            ResolvedCalibrationTargets(
                qids=qids, pairs=[list(pair) for pair in targets.pairs or []]
            ),
            [qid for qid in qids if qid in known],
        )

    def _preflight(
        self,
        project_id: str,
        chip_id: str,
        backend: str,
        spec: CalibrationSpec,
        target_qids: list[str],
        problems: list[CalibrationSpecProblem],
    ) -> None:
        """Report what a task would reject before measuring, from metadata and the database."""
        if self._task_catalog is None:
            return
        try:
            catalog = self._task_catalog(backend)
        except LookupError as exc:
            problems.append(
                _problem(
                    "backend_name",
                    f"task catalog for backend {backend!r} is unavailable, "
                    f"so the spec could not be checked: {exc}",
                )
            )
            return
        tasks = {name: preflight_task_from_info(info) for name, info in catalog.items()}
        if not tasks:
            return
        problems.extend(run_parameter_problems(spec, tasks))
        problems.extend(input_parameter_problems(spec, tasks))
        problems.extend(batch_input_problems(spec))
        qubit_lookup = None
        if self._qubit_data is not None and target_qids:
            qubit_data = self._qubit_data
            qubit_lookup = cached_qubit_data(lambda qid: qubit_data(project_id, chip_id, qid))
            problems.extend(prerequisite_problems(spec, target_qids, tasks, qubit_lookup))
        source_run_parameters = self._source_run_parameters
        source_lookup = (
            (lambda task_id: source_run_parameters(project_id, task_id))
            if qubit_lookup is not None and source_run_parameters is not None
            else None
        )
        policy = get_backend_manifest(backend).session_run_policy
        if policy is None or policy.preflight_validator is None:
            return
        context = build_preflight_context(spec, tasks, target_qids, qubit_lookup, source_lookup)
        problems.extend(
            CalibrationSpecProblem(path=found.path, message=found.message)
            for found in policy.preflight_validator(context)
        )

    def _validate_tasks(
        self,
        project_id: str,
        backend: str,
        spec: CalibrationSpec,
        problems: list[CalibrationSpecProblem],
    ) -> None:
        """Report explicit calls whose task the backend lacks or whose type the step cannot run.

        Default task lists are the templates' own and are not judged.
        """
        types = self.task_types(project_id, backend)
        for step_index, step in enumerate(spec.steps):
            if isinstance(step, ConfigureAllStep) and step.call is not None:
                if step.call.name not in types:
                    problems.append(
                        _problem(
                            f"steps[{step_index}].call",
                            f"task {step.call.name!r} is not available on backend {backend!r}",
                        )
                    )
                continue
            scope = STEP_CATALOG[step.type].task_scope
            if scope is None:
                continue
            own_tasks = getattr(step, "tasks", None)
            # Default lists are the templates' own; only an explicit list is judged.
            if own_tasks is None:
                continue
            for task_index, call in enumerate(own_tasks):
                path = f"steps[{step_index}].tasks[{task_index}]"
                task = call.name
                task_type = types.get(task)
                if task_type is None:
                    problems.append(
                        _problem(path, f"task {task!r} is not available on backend {backend!r}")
                    )
                elif task_type != scope and task_type != "unknown":
                    problems.append(
                        _problem(
                            path,
                            f"task {task!r} is a {task_type} task; {step.type} runs {scope} tasks",
                        )
                    )

    @staticmethod
    def _validate_task_parameters(
        spec: CalibrationSpec, problems: list[CalibrationSpecProblem]
    ) -> None:
        tasks_in_spec = set(spec.all_tasks())
        problems.extend(
            _problem(
                f"task_parameters.{task}",
                f"task {task!r} does not run in this spec",
            )
            for task in spec.task_parameters
            if task not in tasks_in_spec
        )
