"""What the QDash API may assume about a backend it never imports.

The API does not import workflow backends, so a backend package states its API-side
behavior with a :class:`BackendManifest` value. A package publishes it through a
``qdash.manifests`` entry point named after the backend, pointing at an
instance or at a callable that returns one without arguments.
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


@dataclass(frozen=True)
class BackendManifest:
    """The API-side behavior of one backend.

    Attributes:
        name: Backend name as configured in ``plugins.yaml``.
        label: Name used in messages; defaults to ``name``.
        config_tree: Chips have a ``<chip_id>/`` directory in the configuration tree
            (``config/``, ``params/``) that QDash scaffolds, lists, and imports seeds from.
        parameter_yaml_sync: Manual parameter edits also update the chip's ``params/``
            YAML and are published to the config repository.
        session_readout_duration: The backend session is opened with one
            ``readout_duration`` shared by every task in the run, so the API carries the
            task's duration to the session.
        source_dependencies: Installed packages the Agent may read source from when it
            investigates a failure, unless ``QDASH_SOURCE_DEPENDENCIES`` overrides them.
        mux_mapping_validator: Returns the ways a chip's MUX mapping disagrees with the
            layout the backend drives; ``None`` accepts every layout. QDash passes its
            ``MuxMapping`` model.
        mux_layout_requirement: Sentence explaining the layout the validator enforces.
        config_tree_resolver: Returns the configuration tree's root directory. Used only
            when ``config_tree`` is set.
        wiring_path_resolver: Returns a chip's ``wiring.yaml`` that execution locks read.
            Used only when ``config_tree`` is set.
        parameter_yaml_file_names_resolver: Returns the ``params/`` YAML file names that
            a set of output parameters maps to. Used only when ``parameter_yaml_sync`` is
            set.
        parameter_yaml_applier: Returns a context manager that writes output parameters
            into a chip's ``params/`` directory for one qubit or coupling label, holds the
            file locks while the caller commits the database, and restores the original
            files if the block raises. Called with the params directory, the QID, the
            label, and the parameters. Used only when ``parameter_yaml_sync`` is set.

    """

    name: str
    label: str = ""
    config_tree: bool = False
    parameter_yaml_sync: bool = False
    session_readout_duration: bool = False
    source_dependencies: tuple[str, ...] = ()
    mux_mapping_validator: Callable[[Any], list[str]] | None = None
    mux_layout_requirement: str = ""
    config_tree_resolver: Callable[[], Path | None] | None = None
    wiring_path_resolver: Callable[[str], Path | None] | None = None
    parameter_yaml_file_names_resolver: Callable[[dict[str, Any]], set[str]] | None = None
    parameter_yaml_applier: (
        Callable[[Path, str, str, dict[str, Any]], AbstractContextManager[None]] | None
    ) = None

    @property
    def display_name(self) -> str:
        """The name messages use for this backend."""
        return self.label or self.name

    def validate_mux_mapping(self, mapping: Any) -> list[str]:
        """Return why the backend cannot drive ``mapping``; empty when it can."""
        if self.mux_mapping_validator is None:
            return []
        return self.mux_mapping_validator(mapping)

    def config_tree_base(self) -> Path | None:
        """The configuration tree this backend reads, or ``None`` when it has none."""
        if not self.config_tree or self.config_tree_resolver is None:
            return None
        return self.config_tree_resolver()

    def wiring_path(self, chip_id: str) -> Path | None:
        """The chip's ``wiring.yaml`` that execution locks read, or ``None`` without a tree.

        Mirrors ``BaseBackend.resource_wiring_path`` on the workflow side, so the API
        reserves the same hardware scope the run later claims.
        """
        if not self.config_tree or self.wiring_path_resolver is None:
            return None
        return self.wiring_path_resolver(chip_id)

    def resolve_parameter_yaml_file_names(self, parameters: dict[str, Any]) -> set[str]:
        """The ``params/`` YAML files ``parameters`` map to; empty without YAML sync."""
        if not self.parameter_yaml_sync or self.parameter_yaml_file_names_resolver is None:
            return set()
        return set(self.parameter_yaml_file_names_resolver(parameters))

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
        if not self.parameter_yaml_sync or self.parameter_yaml_applier is None:
            return nullcontext()
        return self.parameter_yaml_applier(params_dir, qid, label, parameters)
