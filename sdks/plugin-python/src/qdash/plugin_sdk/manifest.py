"""What the QDash API may assume about a backend it never imports.

The API does not import workflow backends, so a backend package states its API-side
behavior with a :class:`BackendManifest` value. A plugin publishes it as the ``manifest``
of the backend's ``BackendSpec`` in its ``PluginSpec``.
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from qdash.plugin_sdk.compatibility import parse_semver

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from qdash.plugin_sdk.protocols import MuxMappingProtocol


@dataclass(frozen=True)
class ConfigPreset:
    """A complete chip configuration that a new chip can start from instead of hardware files.

    QDash writes the preset's chip into the configuration tree as virtual hardware: one
    QuEL-1 A box per MUX on documentation-only addresses, their wiring and skew, and the
    parameter values below for every qubit.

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
class ConfigTreeSpec:
    """Chips of the backend have a ``<chip_id>/`` directory in a configuration tree.

    Attributes:
        root_resolver: Returns the configuration tree's root directory.
        wiring_path_resolver: Returns a chip's ``wiring.yaml`` that execution locks read.
        presets: Configuration presets a deployment of the backend offers when a chip is
            created; each preset's ``deployment_backend`` must equal the manifest's ``name``.
    """

    root_resolver: Callable[[], Path | None] | None = None
    wiring_path_resolver: Callable[[str], Path | None] | None = None
    presets: tuple[ConfigPreset, ...] = ()


@dataclass(frozen=True)
class ParameterYamlSyncSpec:
    """Manual parameter edits also update the chip's ``params/`` YAML in the tree.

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
class MuxLayoutSpec:
    """The backend drives only some MUX layouts.

    Attributes:
        validator: Returns the ways a chip's MUX mapping disagrees with the layout the
            backend drives.
        requirement: Sentence explaining the layout the validator enforces.
    """

    validator: Callable[[MuxMappingProtocol], list[str]] | None = None
    requirement: str = ""


@dataclass(frozen=True)
class BackendManifest:
    """The API-side behavior of one backend.

    Attributes:
        name: Backend name as configured in ``plugins.yaml``.
        label: Name used in messages; defaults to ``name``.
        config_tree: Chips have a ``<chip_id>/`` directory in the configuration tree
            (``config/``, ``params/``) that QDash scaffolds, lists, and imports seeds from.
            ``None`` means the backend has no configuration tree.
        parameter_yaml_sync: Manual parameter edits also update the chip's ``params/``
            YAML and are published to the config repository. ``None`` turns this off.
        mux_layout: The MUX layouts the backend drives. ``None`` accepts every layout.
        session_readout_duration: The backend session is opened with one
            ``readout_duration`` shared by every task in the run, so the API carries the
            task's duration to the session.
        source_dependencies: Installed packages the Agent may read source from when it
            investigates a failure, unless ``QDASH_SOURCE_DEPENDENCIES`` overrides them.
        bundled_task_module: Dotted path of the backend's task package, such as
            ``"qdash_qubex.tasks"``, when the package ships with the QDash workspace and
            ``builtin_task_catalog.json`` already indexes its tasks. The task catalog
            generator parses it into the built-in catalog, and the API does not parse its
            task module again. Leave it ``None`` for an external plugin, whose tasks the API
            reads from their sources.
        inherits_tasks_from: Name of the backend whose tasks this backend runs when
            ``plugins.yaml`` lists a task for it that it does not define itself, such as
            ``"qubex"`` for a simulator of Qubex hardware. The task catalog then lists the
            other backend's declaration of each such task. ``None`` inherits nothing.
        flow_templates_dir_resolver: Returns the directory of flow templates this backend
            contributes, or ``None`` when it has none. The directory holds a
            ``templates.json`` index in the same format as the core one and the template
            files it names. Every entry's ``backend`` must equal ``name``, and every
            ``filename`` must stay inside the directory.
        sdk_api_version: The ``qdash-plugin-sdk`` contract version the manifest was
            built against, such as ``"1.0.0"``. QDash refuses to load a manifest whose
            version it cannot honor; ``None`` skips the check. A plugin distributed on its
            own must write it as a literal rather than assign the imported
            ``PLUGIN_SDK_API_VERSION``, which follows the installed SDK.
    """

    name: str
    label: str = ""
    config_tree: ConfigTreeSpec | None = None
    parameter_yaml_sync: ParameterYamlSyncSpec | None = None
    mux_layout: MuxLayoutSpec | None = None
    session_readout_duration: bool = False
    source_dependencies: tuple[str, ...] = ()
    bundled_task_module: str | None = None
    inherits_tasks_from: str | None = None
    flow_templates_dir_resolver: Callable[[], Path | None] | None = None
    sdk_api_version: str | None = None

    def __post_init__(self) -> None:
        """Reject a spec of the wrong type, a malformed version, and foreign presets.

        Whether the version is compatible is checked when QDash loads the manifest.

        Raises:
            TypeError: ``config_tree``, ``parameter_yaml_sync`` or ``mux_layout`` is neither
                ``None`` nor its spec type.
            PluginCompatibilityError: ``sdk_api_version`` is not ``MAJOR.MINOR.PATCH``.
            ValueError: A preset names a ``deployment_backend`` other than ``name``, or
                ``inherits_tasks_from`` is empty or names this backend.
        """
        for field_name, value, expected in (
            ("config_tree", self.config_tree, ConfigTreeSpec),
            ("parameter_yaml_sync", self.parameter_yaml_sync, ParameterYamlSyncSpec),
            ("mux_layout", self.mux_layout, MuxLayoutSpec),
        ):
            if value is not None and not isinstance(value, expected):
                msg = (
                    f"Backend manifest {self.name!r} {field_name} is {type(value).__name__}, "
                    f"not {expected.__name__}"
                )
                raise TypeError(msg)
        if self.sdk_api_version is not None:
            parse_semver(self.sdk_api_version)
        if self.inherits_tasks_from is not None and (
            not self.inherits_tasks_from or self.inherits_tasks_from == self.name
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

    @property
    def config_presets(self) -> tuple[ConfigPreset, ...]:
        """Configuration presets a deployment of this backend offers when a chip is created."""
        if self.config_tree is None:
            return ()
        return self.config_tree.presets

    @property
    def mux_layout_requirement(self) -> str:
        """Sentence explaining the MUX layout the backend drives; empty without a rule."""
        if self.mux_layout is None:
            return ""
        return self.mux_layout.requirement

    @property
    def display_name(self) -> str:
        """The name messages use for this backend."""
        return self.label or self.name

    def validate_mux_mapping(self, mapping: MuxMappingProtocol) -> list[str]:
        """Return why the backend cannot drive ``mapping``; empty when it can."""
        if self.mux_layout is None or self.mux_layout.validator is None:
            return []
        return self.mux_layout.validator(mapping)

    def config_tree_base(self) -> Path | None:
        """The configuration tree this backend reads, or ``None`` when it has none."""
        if self.config_tree is None or self.config_tree.root_resolver is None:
            return None
        return self.config_tree.root_resolver()

    def wiring_path(self, chip_id: str) -> Path | None:
        """The chip's ``wiring.yaml`` that execution locks read, or ``None`` without a tree.

        Mirrors ``BaseBackend.resource_wiring_path`` on the workflow side, so the API
        reserves the same hardware scope the run later claims.
        """
        if self.config_tree is None or self.config_tree.wiring_path_resolver is None:
            return None
        return self.config_tree.wiring_path_resolver(chip_id)

    def resolve_flow_templates_dir(self) -> Path | None:
        """The directory of flow templates this backend contributes, or ``None``."""
        if self.flow_templates_dir_resolver is None:
            return None
        return self.flow_templates_dir_resolver()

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
