"""What the Qubex parameter helper calls declare, for the QDash static task catalog.

Qubex tasks declare shared parameters through two helpers of ``qdash_qubex.tasks.base``:
``"readout_duration": readout_duration_run_parameter()`` and
``**required_rabi_normalization_inputs(prefix=..., qid_role=..., invalidates_outputs=...)``.
The QDash task catalog reads task sources without importing them, so it cannot call the helpers;
:data:`TASK_CATALOG_PARAMETER_HELPERS` describes their result instead, as the plain metadata
the catalog publishes for a parameter spec. Both the helpers and this description build on
the definitions here, so they declare the same parameters.

This module imports only the plugin SDK, the Qubex parameter definitions, and the Qubex
configuration constants, so the API loads it with the manifest.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from qdash.plugin_sdk import BackendCapability, ParameterDef, Unit
from qdash_qubex import params
from qdash_qubex.config.constants import DEFAULT_READOUT_DURATION

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "RABI_NORMALIZATION_HELPER",
    "RABI_NORMALIZATION_INPUTS",
    "RABI_NORMALIZATION_QID_ROLES",
    "RABI_NORMALIZATION_UI_GROUP",
    "READOUT_DURATION_DESCRIPTION",
    "READOUT_DURATION_HELPER",
    "TASK_CATALOG_PARAMETER_HELPERS",
    "QubexTaskCatalogParameterHelpers",
]

RABI_NORMALIZATION_HELPER: Final = "required_rabi_normalization_inputs"
"""The name of the helper declaring the Rabi normalization inputs."""

READOUT_DURATION_HELPER: Final = "readout_duration_run_parameter"
"""The name of the helper declaring the shared readout duration run parameter."""

RABI_NORMALIZATION_INPUTS: Final[tuple[ParameterDef, ...]] = (
    params.control_amplitude,
    params.rabi_amplitude,
    params.rabi_phase,
    params.rabi_offset,
    params.rabi_angle,
    params.rabi_noise,
    params.rabi_distance,
    params.rabi_reference_phase,
    params.rabi_r2,
    params.maximum_rabi_frequency,
)
"""The persisted Rabi fit a task needs to normalize its signal."""

RABI_NORMALIZATION_QID_ROLES: Final = frozenset({"self", "control", "target", "coupling"})
"""The ``qid_role`` values ``required_rabi_normalization_inputs`` accepts."""

RABI_NORMALIZATION_UI_GROUP: Final = "Rabi normalization"
"""The UI group the Rabi normalization inputs are shown in, collapsed."""

READOUT_DURATION_DESCRIPTION: Final = (
    "Readout pulse duration shared by the Qubex calibration session."
)
"""The description of the shared readout duration run parameter."""


def _unit_label(unit: Unit | str) -> str:
    return unit.value if isinstance(unit, Unit) else unit


@dataclass(frozen=True)
class QubexTaskCatalogParameterHelpers(BackendCapability):
    """Describes the Qubex parameter helper calls to the QDash static task catalog.

    The QDash API finds this capability in the manifest by its
    ``task_catalog_parameter_defaults`` and ``expand_task_catalog_parameters`` methods.
    """

    def task_catalog_parameter_defaults(self, helper: str) -> dict[str, object] | None:
        """Return the metadata ``readout_duration_run_parameter()`` declares, or ``None``."""
        if helper != READOUT_DURATION_HELPER:
            return None
        return {
            "unit": Unit.ns.value,
            "value_type": "float",
            "default_value": DEFAULT_READOUT_DURATION,
            "description": READOUT_DURATION_DESCRIPTION,
        }

    def expand_task_catalog_parameters(
        self, helper: str, options: Mapping[str, object]
    ) -> dict[str, dict[str, object]] | None:
        """Return the inputs ``**required_rabi_normalization_inputs(**options)`` declares.

        ``options`` may set a string ``prefix``, a ``qid_role`` the helper accepts, and a bool
        ``invalidates_outputs``; anything else, like another helper, returns ``None``.
        """
        known = {"prefix", "qid_role", "invalidates_outputs"}
        if helper != RABI_NORMALIZATION_HELPER or not options.keys() <= known:
            return None
        prefix = options.get("prefix", "")
        qid_role = options.get("qid_role", "self")
        if not isinstance(prefix, str) or qid_role not in RABI_NORMALIZATION_QID_ROLES:
            return None
        invalidates_outputs = options.get("invalidates_outputs", True)
        if not isinstance(invalidates_outputs, bool):
            return None
        return {
            f"{prefix}{parameter.name}": {
                "resolution": "database_required",
                "user_override": "allowed",
                "default_value": None,
                "parameter_name": parameter.name,
                "qid_role": qid_role,
                "unit": _unit_label(parameter.unit),
                "ui_group": RABI_NORMALIZATION_UI_GROUP,
                "ui_group_collapsed": True,
                **({} if invalidates_outputs else {"invalidates_outputs": False}),
            }
            for parameter in RABI_NORMALIZATION_INPUTS
        }


TASK_CATALOG_PARAMETER_HELPERS: Final = QubexTaskCatalogParameterHelpers()
"""The Qubex parameter helpers the ``qubex`` and ``qubex_emulator`` manifests list."""
