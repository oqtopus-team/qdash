"""Which backend plugin's analyzer re-analyzes a task's results.

A stored result records the backend it was measured on, and only that backend's
``ReanalysisSpec`` may re-analyze it: two backends can ship tasks of the same name whose
figures differ, so another backend's analyzer is never borrowed. A backend that reuses
another's analysis lists the same spec in its own manifest, as ``qubex_emulator`` does with
the ``qubex`` spec; manifests inherit no capabilities.

An inline figure, or a result recorded before backends were stored, names no backend; the
deployment's default backend is asked first, then every other known backend in name order.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.api.lib.backend_manifest import get_backend_manifest, list_registered_backend_manifests
from qdash.plugin_sdk import ReanalysisSpec

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.plugin_sdk import BackendManifest, ReanalysisRequest, ReanalysisResult

    Analyzer = Callable[[ReanalysisRequest], ReanalysisResult]

__all__ = ["ReanalyzabilityLookup", "find_analyzer"]


def _manifest_analyzer(manifest: BackendManifest, task_name: str) -> Analyzer | None:
    spec = manifest.get_capability(ReanalysisSpec)
    return spec.analyzer_for(task_name) if spec is not None else None


def find_analyzer(task_name: str, backend_name: str | None = None) -> Analyzer | None:
    """The analyzer a backend plugin registers for ``task_name``'s results.

    With ``backend_name``, only that backend's manifest is asked. Without one, the
    deployment's default backend is asked first, then every other known backend in name
    order. ``None`` means no backend that may re-analyze the result registers an analyzer.
    """
    if backend_name is not None and backend_name != "":
        return _manifest_analyzer(get_backend_manifest(backend_name), task_name)
    default = get_backend_manifest()
    manifests = [
        default,
        *(m for name, m in list_registered_backend_manifests().items() if name != default.name),
    ]
    for manifest in manifests:
        analyzer = _manifest_analyzer(manifest, task_name)
        if analyzer is not None:
            return analyzer
    return None


class ReanalyzabilityLookup:
    """Whether stored results can be re-analyzed, memoized per task name and backend.

    A response that lists many results asks once per distinct pair instead of reading the
    manifests for every row.
    """

    def __init__(self) -> None:
        self._known: dict[tuple[str, str | None], bool] = {}

    def __call__(self, task_name: str, backend_name: str | None) -> bool:
        """Whether a ``task_name`` result measured on ``backend_name`` can be re-analyzed."""
        key = (task_name, backend_name or None)
        if key not in self._known:
            self._known[key] = find_analyzer(task_name, backend_name) is not None
        return self._known[key]
