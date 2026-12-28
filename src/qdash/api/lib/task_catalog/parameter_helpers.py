"""Parameter helper calls that backend plugins teach the static task catalog to read.

A backend's task sources may declare parameters through helper functions of its own, such
as ``"duration": shared_duration()`` or
``**normalization_inputs(prefix="control_", qid_role="control")``. The catalog
never imports task code, so it cannot call those helpers; the backend instead lists, in its
manifest's ``capabilities``, a ``BackendCapability`` that structurally satisfies
:class:`TaskCatalogParameterHelpers` and describes what each helper call publishes:

- ``task_catalog_parameter_defaults(helper)`` returns the metadata a ``"name": helper(...)``
  value starts from, before the call's literal spec keywords are applied, or ``None`` for a
  helper the capability does not know.
- ``expand_task_catalog_parameters(helper, options)`` returns the entries
  ``**helper(**options)`` declares, keyed by parameter name, or ``None`` for an unknown
  helper or options it rejects. ``options`` holds the call's keyword arguments, each read
  with ``ast.literal_eval``; a call with positional or ``**`` arguments, or a keyword that is
  not a literal, is never expanded.

Both return plain built-in values, so the plugin imports nothing from core. Only calls of a
bare name, such as ``helper(...)``, are offered to the capabilities. Capabilities are asked
in backend name order and the first answer wins; a capability two manifests share, such as
one an emulator reuses from the backend it emulates, is asked once. A capability that raises
is logged and treated as not knowing the helper, so one broken plugin does not hide the
other tasks' parameters. Returned metadata is deep-copied, so the catalog never shares a
nested value, such as a list default, with the capability.

Without an installed plugin there are no helpers, and such calls are skipped like any other
call the catalog does not understand. This protocol is a QDash-internal extension point, not
part of the ``qdash.plugin_sdk`` contract; promoting it to an SDK capability is a contract
change.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from qdash.api.lib.backend_manifest import list_registered_backend_manifests

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger(__name__)

_FAILURE = "Ignoring the task catalog parameter helper %r of %s: it failed"

ParameterEntries = Mapping[str, Mapping[str, object]]
"""Parameter metadata by parameter name, as a helper call declares it."""


@runtime_checkable
class TaskCatalogParameterHelpers(Protocol):
    """Describes the parameters a backend's helper calls declare, without running them."""

    def task_catalog_parameter_defaults(self, helper: str) -> Mapping[str, object] | None:
        """Return the metadata a ``"name": helper(...)`` value starts from, or ``None``."""
        ...

    def expand_task_catalog_parameters(
        self, helper: str, options: Mapping[str, object]
    ) -> ParameterEntries | None:
        """Return the entries ``**helper(**options)`` declares, or ``None``."""
        ...


@dataclass(frozen=True)
class ParameterHelpers:
    """The helper capabilities the catalog asks, in order; empty knows no helper."""

    providers: tuple[TaskCatalogParameterHelpers, ...] = ()

    @classmethod
    def of(cls, providers: Iterable[TaskCatalogParameterHelpers]) -> ParameterHelpers:
        """Return helpers asking ``providers`` in order, each distinct object once."""
        unique: list[TaskCatalogParameterHelpers] = []
        for provider in providers:
            if not any(provider is seen for seen in unique):
                unique.append(provider)
        return cls(tuple(unique))

    def value_defaults(self, helper: str) -> dict[str, object] | None:
        """Return a fresh copy of the metadata a ``helper(...)`` value starts from."""
        for provider in self.providers:
            try:
                defaults = provider.task_catalog_parameter_defaults(helper)
            except Exception:
                # The capability is plugin code; any failure stays with that plugin.
                logger.warning(_FAILURE, helper, type(provider).__name__, exc_info=True)
                continue
            if defaults is not None:
                return _copy_metadata(defaults)
        return None

    def expand(self, helper: str, options: Mapping[str, object]) -> dict[str, dict[str, object]]:
        """Return fresh copies of the entries ``**helper(**options)`` declares, or none."""
        for provider in self.providers:
            try:
                entries = provider.expand_task_catalog_parameters(helper, dict(options))
            except Exception:
                # The capability is plugin code; any failure stays with that plugin.
                logger.warning(_FAILURE, helper, type(provider).__name__, exc_info=True)
                continue
            if entries is not None:
                return {name: _copy_metadata(metadata) for name, metadata in entries.items()}
        return {}


def _copy_metadata(metadata: Mapping[str, object]) -> dict[str, object]:
    return {key: copy.deepcopy(value) for key, value in metadata.items()}


NO_PARAMETER_HELPERS = ParameterHelpers()
"""Helpers that know no helper call, as in a deployment without backend plugins."""


def installed_parameter_helpers() -> ParameterHelpers:
    """Return the helper capabilities of every registered backend manifest.

    Manifests that cannot be loaded leave no helpers, as for the bundled task modules.
    """
    try:
        manifests = list_registered_backend_manifests()
    except (ImportError, RuntimeError, TypeError, ValueError) as exc:
        logger.warning("Cannot load backend manifests to find parameter helpers: %s", exc)
        return NO_PARAMETER_HELPERS
    return ParameterHelpers.of(
        capability
        for manifest in manifests.values()
        for capability in manifest.capabilities
        if isinstance(capability, TaskCatalogParameterHelpers)
    )
