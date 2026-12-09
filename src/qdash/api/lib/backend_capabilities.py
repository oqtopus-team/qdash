"""What the API may assume about the calibration backend a deployment runs on.

The API never imports a workflow backend, so it cannot ask one what it supports. This
module records, per backend name, the behavior that differs between backends on the API
side: whether chips have a configuration directory tree (the ``qubex-config`` layout),
whether a manual edit is written back to that tree's parameter YAML and published to the
config repository, whether the session takes the task's ``readout_duration``, which MUX
layouts the backend can drive, and which installed packages the Agent may read.

``qubex`` and ``fake`` are built in. Any other backend, such as a lab adapter enabled in
``backend.yaml``, gets the defaults of :class:`BackendCapabilities`: its chips live only
in MongoDB and no Qubex assumption applies.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.backends.qubex.mux_mapping import qubex_mux_mapping_errors
from qdash.backends.qubex.paths import qubex_wiring_path, resolve_qubex_config_dir
from qdash.common.config.backend import get_default_backend

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from qdash.common.mux_mapping import MuxMapping


@dataclass(frozen=True)
class BackendCapabilities:
    """The API-side behavior of one backend.

    Attributes:
        name: Backend name as configured in ``backend.yaml``.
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
            layout the backend drives; ``None`` accepts every layout.
        mux_layout_requirement: Sentence explaining the layout the validator enforces.

    """

    name: str
    label: str = ""
    config_tree: bool = False
    parameter_yaml_sync: bool = False
    session_readout_duration: bool = False
    source_dependencies: tuple[str, ...] = ()
    mux_mapping_validator: Callable[[MuxMapping], list[str]] | None = None
    mux_layout_requirement: str = ""

    @property
    def display_name(self) -> str:
        """The name messages use for this backend."""
        return self.label or self.name

    def validate_mux_mapping(self, mapping: MuxMapping) -> list[str]:
        """Return why the backend cannot drive ``mapping``; empty when it can."""
        if self.mux_mapping_validator is None:
            return []
        return self.mux_mapping_validator(mapping)

    def config_tree_base(self) -> Path | None:
        """The configuration tree this backend reads, or ``None`` when it has none."""
        return resolve_qubex_config_dir() if self.config_tree else None

    def wiring_path(self, chip_id: str) -> Path | None:
        """The chip's ``wiring.yaml`` that execution locks read, or ``None`` without a tree.

        Mirrors ``BaseBackend.resource_wiring_path`` on the workflow side, so the API
        reserves the same hardware scope the run later claims.
        """
        return qubex_wiring_path(chip_id) if self.config_tree else None


QUBEX = BackendCapabilities(
    name="qubex",
    label="Qubex",
    config_tree=True,
    parameter_yaml_sync=True,
    session_readout_duration=True,
    source_dependencies=("qubex", "qubecalib"),
    mux_mapping_validator=qubex_mux_mapping_errors,
    mux_layout_requirement=(
        "Qubex requires every qubit to be in a MUX, and MUX N to list qubits "
        "4N, 4N+1, 4N+2, 4N+3 in this order"
    ),
)
# The fake backend simulates Qubex from the same configuration tree, but its results are
# never written back to the tree or published, and it drives any MUX layout.
FAKE = BackendCapabilities(
    name="fake",
    config_tree=True,
    session_readout_duration=True,
    source_dependencies=("qubex", "qubecalib"),
)
_BUILTIN: dict[str, BackendCapabilities] = {caps.name: caps for caps in (QUBEX, FAKE)}


def get_backend_capabilities(backend: str | None = None) -> BackendCapabilities:
    """Return the capabilities of ``backend``, or of the deployment's default backend.

    A backend without built-in capabilities is database-only: no configuration tree, no
    YAML write-back, no session-wide ``readout_duration``, and no MUX layout rule.
    """
    name = get_default_backend() if backend is None or backend == "" else backend
    builtin = _BUILTIN.get(name)
    if builtin is not None:
        return builtin
    return BackendCapabilities(name=name)
