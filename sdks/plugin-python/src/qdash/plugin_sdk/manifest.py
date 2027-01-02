"""What the QDash API may assume about a backend it never imports.

The API does not import workflow backends, so a backend package states its API-side
behavior with a :class:`BackendManifest` value. A plugin publishes it as the ``manifest``
of the backend's ``BackendSpec`` in its ``PluginSpec``.

The manifest itself holds only what every backend has. Behavior only some backends have,
such as a configuration tree or a MUX layout rule, is an opt-in
:class:`BackendCapability` listed in ``capabilities``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, TypeVar

from qdash.plugin_sdk.compatibility import parse_semver
from qdash.plugin_sdk.target_planner import _PLAN_KINDS

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from qdash.plugin_sdk.protocols import MuxMappingProtocol
    from qdash.plugin_sdk.target_planner import TargetPlanKind

__all__ = [
    "BackendCapability",
    "BackendManifest",
    "ChipSetupError",
    "ChipSetupRequest",
    "ChipSetupSource",
    "ChipSetupSpec",
    "ConfigPreset",
    "ConfigTreeSpec",
    "MuxLayoutSpec",
    "ParameterYamlSyncSpec",
    "PreflightCalibrationCallInfo",
    "PreflightCallInfo",
    "PreflightContext",
    "PreflightProblem",
    "PreflightTaskInfo",
    "SeedImportSpec",
    "SeedParameterFile",
    "SessionRunPolicySpec",
]


@dataclass(frozen=True)
class ConfigPreset:
    """A complete chip configuration that a new chip can start from instead of hardware files.

    The ``preset_writer`` of the backend's :class:`ChipSetupSpec` writes the preset's chip
    into the configuration tree as virtual hardware, with the parameter values below for
    every qubit.

    Attributes:
        preset_id: Identifier clients send to choose the preset.
        name: Name shown to users.
        description: Sentence describing the chip the preset writes.
        deployment_backend: Backend a deployment must run to offer the preset.
        topology_id: Chip topology the preset's chip uses.
        n_qubits: Number of qubits of the chip.
        mux_count: Number of MUXes of the chip, four qubits each.
        workflow_template_id: Workflow template that brings the chip up.
        param_value_generators: ``(file name, generator)`` pairs; each generator returns
            the value of the ``params/`` file for a physical qubit number. Files not listed
            keep their template's empty ``data``.

    """

    preset_id: str
    name: str
    description: str
    deployment_backend: str
    topology_id: str
    n_qubits: int
    mux_count: int
    workflow_template_id: str
    param_value_generators: tuple[tuple[str, Callable[[int], float]], ...] = ()


@dataclass(frozen=True)
class BackendCapability:
    """Shared base of every opt-in backend capability, looked up by type.

    Two families subclass it. The declarative ``*Spec`` capabilities in this module, such
    as :class:`ConfigTreeSpec`, describe a backend to the API without importing it and go
    in :attr:`BackendManifest.capabilities`. The runtime capabilities in
    :mod:`qdash.plugin_sdk.capabilities`, such as ``ParameterExportCapability`` and
    ``BeforeTaskRunHook``, add behavior to a running backend in the workflow and go in
    ``BaseBackend.capabilities`` or ``BaseBackend.get_capabilities()``.

    A manifest holds at most one capability of each type. On the API side, a backend whose
    manifest lists none is database-only: its chips live only in MongoDB and no
    configuration tree, YAML sync, session run policy or MUX layout rule applies.
    """


@dataclass(frozen=True)
class ConfigTreeSpec(BackendCapability):
    """Chips of the backend have a ``<chip_id>/`` directory in a configuration tree.

    Attributes:
        root_resolver: Returns the configuration tree's root directory.
        wiring_path_resolver: Returns a chip's ``wiring.yaml`` that execution locks read.
    """

    root_resolver: Callable[[], Path | None] | None = None
    wiring_path_resolver: Callable[[str], Path | None] | None = None


class ChipSetupError(ValueError):
    """A chip directory cannot be set up as asked; the message is for the user.

    Chip setup and seed import callbacks raise it for a request the user can correct, such
    as a source system without wiring or a controller backend the templates do not cover.
    """


@dataclass(frozen=True)
class ChipSetupSource:
    """An existing system in the configuration tree whose hardware files a new chip can copy.

    Attributes:
        system_id: Name of the system's directory, which is also its chip ID.
        controller_backend: Controller backend the system runs, one of the spec's
            ``controller_backends`` when the backend lists any.
        mux_count: Number of MUXes the system's wiring describes.
        files: Names of the hardware files a new chip copies from the system.
    """

    system_id: str
    controller_backend: str
    mux_count: int
    files: tuple[str, ...] = ()


@dataclass(frozen=True)
class ChipSetupRequest:
    """What QDash asks a :class:`ChipSetupSpec` writer to put in a new chip directory.

    Attributes:
        chip_id: ID of the new chip, which is also the name of its directory.
        n_qubits: Number of qubits of the chip's topology.
        backend_label: Name messages use for the deployment backend.
        controller_backend: Controller backend the user chose, already checked against
            the spec's ``controller_backends``; ``None`` leaves the choice to the writer,
            which takes the source system's or the spec's default.
        source_dir: Directory of the existing system whose hardware files the chip copies,
            or ``None`` to start from the backend's templates. QDash has checked that the
            directory exists and that its name is a valid, unreserved chip ID.
    """

    chip_id: str
    n_qubits: int
    backend_label: str
    controller_backend: str | None = None
    source_dir: Path | None = None


@dataclass(frozen=True)
class ChipSetupSpec(BackendCapability):
    """The backend writes a new chip's directory in the configuration tree.

    QDash validates the request, creates an empty staging directory inside the tree, calls
    a writer to fill it, and moves it to ``<tree>/<chip_id>/`` only when the writer returns.
    QDash never modifies an existing chip directory. Requires :class:`ConfigTreeSpec`.

    Attributes:
        writer: Fills a staging directory with the files of a new chip and returns the
            controller backend the files are for, or ``None`` when the backend has no such
            notion. Raises :class:`ChipSetupError` for a request the user can correct.
        source_describer: Returns how a directory of the tree can serve as the source of
            a new chip's hardware files, or ``None`` when it cannot. Without it, a new chip
            cannot copy another system's files.
        preset_writer: Fills a staging directory with the virtual device of a preset and
            returns its controller backend, as ``writer`` does. Required with ``presets``.
        controller_backends: Controller backends a new chip may run, such as the control
            hardware families the backend drives; empty when the backend has none.
        default_controller_backend: The controller backend a new chip runs when the user
            chooses none. Must be one of ``controller_backends``, and is required when it
            lists any.
        presets: Configuration presets a deployment of the backend offers when a chip is
            created; each preset's ``deployment_backend`` must equal the manifest's ``name``.

    Raises:
        ValueError: ``presets`` is given without ``preset_writer``, or the default
            controller backend is missing from or not one of ``controller_backends``.
    """

    writer: Callable[[Path, ChipSetupRequest], str | None]
    source_describer: Callable[[Path], ChipSetupSource | None] | None = None
    preset_writer: Callable[[Path, ChipSetupRequest, ConfigPreset], str | None] | None = None
    controller_backends: tuple[str, ...] = ()
    default_controller_backend: str | None = None
    presets: tuple[ConfigPreset, ...] = ()

    def __post_init__(self) -> None:
        """Reject presets without a writer and an inconsistent default controller backend."""
        if self.presets and self.preset_writer is None:
            msg = "ChipSetupSpec presets need a preset_writer"
            raise ValueError(msg)
        if self.controller_backends:
            if self.default_controller_backend not in self.controller_backends:
                msg = (
                    "ChipSetupSpec default_controller_backend must be one of "
                    f"{list(self.controller_backends)}, not {self.default_controller_backend!r}"
                )
                raise ValueError(msg)
        elif self.default_controller_backend is not None:
            msg = "ChipSetupSpec default_controller_backend needs controller_backends"
            raise ValueError(msg)


@dataclass(frozen=True)
class SeedParameterFile:
    """The seed values one of the backend's parameter files holds.

    Attributes:
        unit: Unit of every value in the file; empty when the file names none.
        values: Value of each label the file lists, keyed by the backend's label, such as
            ``"Q00"``. ``None`` marks a label the file lists without a value.
    """

    unit: str
    values: Mapping[str, object]


@dataclass(frozen=True)
class SeedImportSpec(BackendCapability):
    """Seed parameters can be imported from the chip's parameter files in the tree.

    Requires :class:`ConfigTreeSpec`.

    Attributes:
        params_dir_resolver: Returns the chip's parameter directory from the tree's root
            and the chip ID.
        parameter_lister: Returns the names of the parameters a parameter directory holds.
        parameter_reader: Returns the seed values of one parameter in a parameter
            directory, or ``None`` when the directory has no file for it.
        qid_parser: Returns the QDash qubit ID, such as ``"0"``, that a label of a parameter
            file names, or ``None`` when the label names no single qubit, such as a coupling.
    """

    params_dir_resolver: Callable[[Path, str], Path]
    parameter_lister: Callable[[Path], list[str]]
    parameter_reader: Callable[[Path, str], SeedParameterFile | None]
    qid_parser: Callable[[str], str | None]


@dataclass(frozen=True)
class ParameterYamlSyncSpec(BackendCapability):
    """Manual parameter edits also update the chip's ``params/`` YAML in the tree.

    Edits are also published to the config repository. Requires :class:`ConfigTreeSpec`.

    Attributes:
        file_names_resolver: Returns the ``params/`` YAML file names a set of output
            parameters maps to.
        applier: Returns a context manager that writes output parameters into a chip's
            ``params/`` directory for one qubit or coupling label, holds the file locks while
            the caller commits the database, and restores the files if the block raises.
    """

    file_names_resolver: Callable[[dict[str, Any]], set[str]] | None = None
    applier: Callable[[Path, str, str, dict[str, Any]], AbstractContextManager[None]] | None = None


@dataclass(frozen=True)
class MuxLayoutSpec(BackendCapability):
    """The backend drives only some MUX layouts.

    Attributes:
        validator: Returns the ways a chip's MUX mapping disagrees with the layout the
            backend drives.
        requirement: Sentence explaining the layout the validator enforces.
    """

    validator: Callable[[MuxMappingProtocol], list[str]] | None = None
    requirement: str = ""


@dataclass(frozen=True)
class PreflightProblem:
    """A problem a backend's preflight validator finds in a calibration pipeline spec.

    Attributes:
        path: Dotted path into the spec, such as ``"default_run_parameters.x"`` or
            ``"steps[0].tasks[1].run.x"``.
        message: Sentence explaining the problem to the user.
    """

    path: str
    message: str


@dataclass(frozen=True)
class PreflightTaskInfo:
    """The catalog metadata of one task, as a preflight validator reads it.

    Attributes:
        name: Task name.
        input_parameters: Declared calibration inputs by name, each a mapping of the task
            catalog's input metadata (``value_type``, ``resolution``, ``parameter_name``...).
        run_parameters: Declared run parameters by name, each a mapping with at least
            ``value_type`` and the default ``value``.
        output_parameters: Names of the parameters the task publishes.
    """

    name: str
    input_parameters: Mapping[str, Mapping[str, Any]]
    run_parameters: Mapping[str, Mapping[str, Any]]
    output_parameters: tuple[str, ...]


@dataclass(frozen=True)
class PreflightCallInfo:
    """A task call the spec spells out with its own run values.

    Attributes:
        path: Spec path of the call, such as ``"steps[0].tasks[1]"``.
        task_name: Task the call runs.
        run: Run overrides the call sets, by parameter name, as the spec writes them.
    """

    path: str
    task_name: str
    run: Mapping[str, Any]


@dataclass(frozen=True)
class PreflightCalibrationCallInfo:
    """A qubit calibration call of the pipeline, in run order, with its data prerequisites.

    Attributes:
        path: Spec path of the call.
        task_name: Task the call runs.
        persists_outputs: Whether the call publishes its outputs to the calibration data.
        missing_inputs: ``database_required`` inputs that neither an earlier call writes nor
            the calibration data holds, keyed by parameter name, with the target qubits that
            lack each.
        produced_before: Parameters that earlier persisting calls of the pipeline write.
    """

    path: str
    task_name: str
    persists_outputs: bool
    missing_inputs: Mapping[str, tuple[str, ...]]
    produced_before: frozenset[str]


@dataclass(frozen=True)
class PreflightContext:
    """What QDash knows about a calibration pipeline before it runs.

    QDash builds it from the spec, the task catalog, and the database for a
    :class:`SessionRunPolicySpec` ``preflight_validator``. Run values appear as the spec
    writes them: a bare value or ``{"value": ..., "value_type": ...}``.

    Attributes:
        default_run_parameters: The spec's shared run values, by parameter name.
        task_run_overrides: Per-task run values from the spec's ``task_parameters``.
        explicit_calls: Calls the spec spells out, in spec order.
        calibration_calls: Qubit calibration calls in run order; empty without target
            qubits or calibration data.
        target_qids: Qubits the pipeline targets.
        tasks: Catalog metadata of the backend's tasks, by name.
        qubit_data: Returns a qubit's calibration data
            (``{"name": {"value": ..., "task_id": ...}}``), or ``None`` when unavailable.
        source_run_parameters: Returns the run parameters recorded on a task result by
            task ID (``None`` for an unknown result), or is ``None`` when unavailable.
        pipeline_tasks: Names of the tasks the pipeline runs, in first-run order, including
            the default task lists of steps that spell out none.
    """

    default_run_parameters: Mapping[str, Any]
    task_run_overrides: Mapping[str, Mapping[str, Any]]
    explicit_calls: tuple[PreflightCallInfo, ...]
    calibration_calls: tuple[PreflightCalibrationCallInfo, ...]
    target_qids: tuple[str, ...]
    tasks: Mapping[str, PreflightTaskInfo]
    qubit_data: Callable[[str], Mapping[str, Any]] | None = None
    source_run_parameters: Callable[[str], Mapping[str, Any] | None] | None = None
    pipeline_tasks: tuple[str, ...] = ()


@dataclass(frozen=True)
class SessionRunPolicySpec(BackendCapability):
    """Backend rules for the run values of a session and the pipelines it runs.

    Run values here are as a caller writes them: a bare value or
    ``{"value": ..., "value_type": ...}``. Every builder returns shared
    ``default_run_parameters`` in canonical form; an empty result sets none.

    Attributes:
        session_run_parameters_builder: Returns the shared run values a single catalog task
            run opens its session with, from the task's declared run parameters and the
            caller's run overrides.
        preflight_validator: Returns the backend-specific problems of a calibration
            pipeline, which QDash reports with its own checks from the ``/validate`` dry run.
        session_run_parameters: Declarations, such as ``{"value_type": "float"}``, of run
            parameters that configure the whole session. QDash accepts them as run
            overrides of a re-executed task that does not declare them, checks them against
            these declarations, and keeps them as task overrides only for a task that does.
        reexecution_run_parameters_builder: Returns the shared run values a re-execution of
            a recorded task result opens its session with, from the caller's run overrides
            and the result's recorded run and input parameters. Raises ``ValueError``, whose
            message QDash shows the user, when the record cannot be reproduced.
    """

    session_run_parameters_builder: (
        Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]] | None
    ) = None
    preflight_validator: Callable[[PreflightContext], list[PreflightProblem]] | None = None
    session_run_parameters: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    reexecution_run_parameters_builder: (
        Callable[[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]]
        | None
    ) = None


_CapabilityT = TypeVar("_CapabilityT", bound=BackendCapability)

_REQUIRES_CONFIG_TREE: Final = (ChipSetupSpec, SeedImportSpec, ParameterYamlSyncSpec)
_BACKEND_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9_]*$")
_PLANNER_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$")


@dataclass(frozen=True)
class BackendManifest:
    """The API-side behavior of one backend: static metadata the API reads.

    A :class:`~qdash.plugin_sdk.BackendSpec` carries the manifest next to the backend's
    adapter. The API reads the manifest without importing the adapter, so nothing here may
    need the backend's hardware library; what runs on a worker belongs on the
    ``BaseBackend`` the adapter builds, and its capabilities on ``BaseBackend.capabilities``.

    Attributes:
        name: Backend name as configured in ``plugins.yaml``.
        label: Name used in messages; defaults to ``name``.
        source_dependencies: Installed packages the Agent may read source from when it
            investigates a failure, unless ``QDASH_SOURCE_DEPENDENCIES`` overrides them.
        bundled_task_module: Dotted path of the backend's task package, such as
            ``"qdash_qubex.tasks"``, when the plugin ships a generated task catalog of it.
            QDash's task catalog generator parses the package into the file
            ``bundled_task_catalog_resolver`` returns, and the API serves the tasks from that
            file without parsing the package again. Leave it ``None`` for a plugin whose
            tasks the API reads from their sources. Requires
            ``bundled_task_catalog_resolver``.
        bundled_task_catalog_resolver: Returns the plugin's generated task catalog: a
            version 1 catalog JSON file that lists only this backend's tasks. Set exactly
            when ``bundled_task_module`` is.
        inherits_tasks_from: Name of the backend whose tasks this backend runs when
            ``plugins.yaml`` lists a task for it that it does not define itself, such as
            ``"qubex"`` for a simulator of Qubex hardware. The task catalog then lists the
            other backend's declaration of each such task. ``None`` inherits nothing.
        flow_templates_dir_resolver: Returns the directory of flow templates this backend
            contributes, or ``None`` when it has none. The directory holds a
            ``templates.json`` index in the same format as the core one and the template
            files it names. Every entry's ``backend`` must equal ``name``, and every
            ``filename`` must stay inside the directory.
        capabilities: The opt-in behaviors of the backend, at most one of each
            :class:`BackendCapability` type. Read them with :meth:`get_capability` or the
            helpers below.
        sdk_api_version: An optional override of the ``qdash-plugin-sdk`` contract version,
            such as ``"1.0.0"``, for a manifest registered without a ``PluginSpec``. A
            manifest a ``PluginSpec`` publishes inherits the spec's version and leaves this
            ``None``. QDash refuses a manifest whose override it cannot honor. Write it as a
            literal, never the imported ``PLUGIN_SDK_API_VERSION``, which follows the
            installed SDK.
        topologies_dir_resolver: Returns the directory of chip topology templates this
            backend contributes, or ``None`` when it has none. Each ``*.yaml`` or ``*.yml``
            file in it is one topology in the same format as the core
            ``config/domain/topologies/`` files, and its ``id`` must equal the file name
            without the suffix. A core topology wins over a plugin one with the same ID.
        metrics_path_resolver: Returns the ``metrics.yaml`` file of metric definitions this
            backend contributes, or ``None`` when it has none. The file uses the
            ``qubit_metrics`` and ``coupling_metrics`` sections of the core
            ``config/domain/metrics.yaml``, and a metric's ``unit`` may be a custom label
            such as ``"dBm"``. A core metric wins over a plugin one with the same key.
        default_target_planners: Name of the target planner that plans a step which names
            none, by kind of step (see :data:`~qdash.plugin_sdk.TargetPlanKind`), such as
            ``{"two_qubit": "my-lab-cr"}``. Each is the name of an installed
            :class:`~qdash.plugin_sdk.TargetPlannerSpec`. A kind left out uses QDash's
            ``"identity"`` planner, which runs every candidate as given. The worker plans
            with them, and the API previews a run from them. The manifest keeps a read-only
            copy, so a later change to the mapping passed in does not reach it. The hash leaves
            this field out.
    """

    name: str
    label: str = ""
    source_dependencies: tuple[str, ...] = ()
    bundled_task_module: str | None = None
    bundled_task_catalog_resolver: Callable[[], Path | None] | None = None
    inherits_tasks_from: str | None = None
    flow_templates_dir_resolver: Callable[[], Path | None] | None = None
    capabilities: tuple[BackendCapability, ...] = ()
    sdk_api_version: str | None = None
    topologies_dir_resolver: Callable[[], Path | None] | None = None
    metrics_path_resolver: Callable[[], Path | None] | None = None
    default_target_planners: Mapping[TargetPlanKind, str] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        """Reject malformed capabilities, a malformed version, and foreign presets.

        Whether the version is compatible is checked when QDash loads the manifest.

        Raises:
            TypeError: ``capabilities`` is not a tuple of ``BackendCapability``, or
                ``default_target_planners`` is not a mapping.
            ValueError: Two capabilities share a type, a capability lacks the
                ``ConfigTreeSpec`` it requires, a preset names a ``deployment_backend`` other
                than ``name``, ``inherits_tasks_from`` is empty, not a backend name, or
                names this backend, only one of ``bundled_task_module`` and
                ``bundled_task_catalog_resolver`` is set, or ``default_target_planners`` has
                an unknown kind or a malformed planner name.
            PluginCompatibilityError: ``sdk_api_version`` is not ``MAJOR.MINOR.PATCH``.
        """
        self._check_capabilities()
        self._check_default_target_planners()
        if (self.bundled_task_module is None) != (self.bundled_task_catalog_resolver is None):
            msg = (
                f"Backend manifest {self.name!r} must set bundled_task_module and "
                "bundled_task_catalog_resolver together"
            )
            raise ValueError(msg)
        if self.sdk_api_version is not None:
            parse_semver(self.sdk_api_version)
        if self.inherits_tasks_from is not None and (
            not isinstance(self.inherits_tasks_from, str)
            or _BACKEND_NAME_PATTERN.fullmatch(self.inherits_tasks_from) is None
            or self.inherits_tasks_from == self.name
        ):
            msg = (
                f"Backend manifest {self.name!r} inherits_tasks_from must name another "
                f"backend, not {self.inherits_tasks_from!r}"
            )
            raise ValueError(msg)
        for preset in self.config_presets:
            if preset.deployment_backend != self.name:
                msg = (
                    f"Backend manifest {self.name!r} publishes configuration preset "
                    f"{preset.preset_id!r} for deployment backend "
                    f"{preset.deployment_backend!r}; a manifest may publish only its own presets"
                )
                raise ValueError(msg)

    def _check_default_target_planners(self) -> None:
        if not isinstance(self.default_target_planners, Mapping):
            msg = f"Backend manifest {self.name!r} default_target_planners must be a mapping"
            raise TypeError(msg)
        planners = MappingProxyType(dict(self.default_target_planners))
        object.__setattr__(self, "default_target_planners", planners)
        for kind, planner in planners.items():
            if kind not in _PLAN_KINDS:
                msg = (
                    f"Backend manifest {self.name!r} default_target_planners has unknown kind "
                    f"{kind!r}: use one of {sorted(_PLAN_KINDS)}"
                )
                raise ValueError(msg)
            if not isinstance(planner, str) or _PLANNER_NAME_PATTERN.fullmatch(planner) is None:
                msg = (
                    f"Backend manifest {self.name!r} default_target_planners must name a target "
                    f"planner for {kind!r}, such as 'my-lab-cr', not {planner!r}"
                )
                raise ValueError(msg)

    def _check_capabilities(self) -> None:
        if not isinstance(self.capabilities, tuple):
            msg = f"Backend manifest {self.name!r} capabilities must be a tuple"
            raise TypeError(msg)
        seen: set[type[BackendCapability]] = set()
        for capability in self.capabilities:
            if not isinstance(capability, BackendCapability):
                msg = (
                    f"Backend manifest {self.name!r} capability {type(capability).__name__} "
                    "is not a BackendCapability"
                )
                raise TypeError(msg)
            if type(capability) in seen:
                msg = (
                    f"Backend manifest {self.name!r} lists capability "
                    f"{type(capability).__name__} more than once"
                )
                raise ValueError(msg)
            seen.add(type(capability))
        if ConfigTreeSpec in seen:
            return
        for required_by in _REQUIRES_CONFIG_TREE:
            if required_by in seen:
                msg = (
                    f"Backend manifest {self.name!r} lists {required_by.__name__}, which "
                    "requires ConfigTreeSpec"
                )
                raise ValueError(msg)

    def get_capability(self, cap_type: type[_CapabilityT]) -> _CapabilityT | None:
        """Return the capability of type ``cap_type``, or ``None`` when the backend lacks it."""
        for capability in self.capabilities:
            if isinstance(capability, cap_type):
                return capability
        return None

    def has_capability(self, cap_type: type[BackendCapability]) -> bool:
        """Whether the manifest lists a capability of type ``cap_type``.

        This checks only that a capability of that type is registered, not any feature
        flag on it; read the flags from :meth:`get_capability`.
        """
        return self.get_capability(cap_type) is not None

    def capability_names(self) -> tuple[str, ...]:
        """The class names of the listed capabilities, in order, such as ``"ConfigTreeSpec"``."""
        return tuple(type(capability).__name__ for capability in self.capabilities)

    @property
    def config_tree(self) -> ConfigTreeSpec | None:
        """The configuration tree chips of this backend live in, or ``None``."""
        return self.get_capability(ConfigTreeSpec)

    @property
    def chip_setup(self) -> ChipSetupSpec | None:
        """How the backend sets up a new chip in the tree, or ``None`` when it does not."""
        return self.get_capability(ChipSetupSpec)

    @property
    def seed_import(self) -> SeedImportSpec | None:
        """Seed import from the chip's ``params/`` YAML, or ``None`` when unsupported."""
        return self.get_capability(SeedImportSpec)

    @property
    def parameter_yaml_sync(self) -> ParameterYamlSyncSpec | None:
        """How manual edits are written back to ``params/`` YAML, or ``None``."""
        return self.get_capability(ParameterYamlSyncSpec)

    @property
    def mux_layout(self) -> MuxLayoutSpec | None:
        """The MUX layouts the backend drives, or ``None`` when it drives every layout."""
        return self.get_capability(MuxLayoutSpec)

    @property
    def session_run_policy(self) -> SessionRunPolicySpec | None:
        """The backend's session run policy, or ``None`` when it has none."""
        return self.get_capability(SessionRunPolicySpec)

    @property
    def config_presets(self) -> tuple[ConfigPreset, ...]:
        """Configuration presets a deployment of this backend offers when a chip is created."""
        setup = self.chip_setup
        return () if setup is None else setup.presets

    @property
    def mux_layout_requirement(self) -> str:
        """Sentence explaining the MUX layout the backend drives; empty without a rule."""
        layout = self.mux_layout
        return "" if layout is None else layout.requirement

    @property
    def display_name(self) -> str:
        """The name messages use for this backend."""
        return self.label or self.name

    def validate_mux_mapping(self, mapping: MuxMappingProtocol) -> list[str]:
        """Return why the backend cannot drive ``mapping``; empty when it can."""
        layout = self.mux_layout
        if layout is None or layout.validator is None:
            return []
        return layout.validator(mapping)

    def config_tree_base(self) -> Path | None:
        """The configuration tree this backend reads, or ``None`` when it has none."""
        tree = self.config_tree
        if tree is None or tree.root_resolver is None:
            return None
        return tree.root_resolver()

    def wiring_path(self, chip_id: str) -> Path | None:
        """The chip's ``wiring.yaml`` that execution locks read, or ``None`` without a tree.

        Mirrors ``WiringCapability.resource_wiring_path`` on the workflow side, so the API
        reserves the same hardware scope the run later claims.
        """
        tree = self.config_tree
        if tree is None or tree.wiring_path_resolver is None:
            return None
        return tree.wiring_path_resolver(chip_id)

    def resolve_bundled_task_catalog(self) -> Path | None:
        """The plugin's generated task catalog file, or ``None`` when it ships none."""
        if self.bundled_task_catalog_resolver is None:
            return None
        return self.bundled_task_catalog_resolver()

    def resolve_flow_templates_dir(self) -> Path | None:
        """The directory of flow templates this backend contributes, or ``None``."""
        if self.flow_templates_dir_resolver is None:
            return None
        return self.flow_templates_dir_resolver()

    def resolve_topologies_dir(self) -> Path | None:
        """The directory of topology templates this backend contributes, or ``None``."""
        if self.topologies_dir_resolver is None:
            return None
        return self.topologies_dir_resolver()

    def resolve_metrics_path(self) -> Path | None:
        """The ``metrics.yaml`` file of metric definitions this backend contributes, or ``None``."""
        if self.metrics_path_resolver is None:
            return None
        return self.metrics_path_resolver()

    def resolve_parameter_yaml_file_names(self, parameters: dict[str, Any]) -> set[str]:
        """The ``params/`` YAML files ``parameters`` map to; empty without YAML sync."""
        sync = self.parameter_yaml_sync
        if sync is None or sync.file_names_resolver is None:
            return set()
        return set(sync.file_names_resolver(parameters))

    def apply_parameter_yaml_update(
        self,
        params_dir: Path,
        qid: str,
        label: str,
        parameters: dict[str, Any],
    ) -> AbstractContextManager[None]:
        """Write ``parameters`` to the chip's ``params/`` YAML for the caller's block.

        Returns a no-op context manager when the backend has no YAML sync.
        """
        sync = self.parameter_yaml_sync
        if sync is None or sync.applier is None:
            return nullcontext()
        return sync.applier(params_dir, qid, label, parameters)
