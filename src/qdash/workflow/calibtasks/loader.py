"""Register the calibration tasks of one backend on first use.

Importing ``qdash.workflow.calibtasks`` registers no task, so a process that runs a
non-Qubex backend never imports ``qubex``. Every runtime entry point that reads
``BaseTask.registry[backend]`` calls ``ensure_backend_tasks_loaded(backend)`` first:

- ``qubex`` imports the built-in Qubex tasks, then the ``qubex`` directories of
  ``CALIB_TASKS_EXTRA_PATHS``.
- ``fake`` also imports the built-in fake tasks and the ``fake`` directories, then routes
  the configured qubex tasks to the fake backend. Custom tasks load before the routing so
  the fake backend borrows a custom replacement of a qubex task.
- Any other backend loads only its own ``CALIB_TASKS_EXTRA_PATHS`` directories.

Built-in tasks always load before the custom ones, so a custom task replaces a built-in one
of the same name.
"""

from __future__ import annotations

import importlib

from qdash.workflow.calibtasks.extensions import TASK_LOAD_LOCK, load_custom_tasks

_BUILTIN_TASK_PACKAGES: dict[str, tuple[str, ...]] = {
    "qubex": ("qdash.workflow.calibtasks.qubex",),
    "fake": ("qdash.workflow.calibtasks.qubex", "qdash.workflow.calibtasks.fake"),
}
_CUSTOM_TASK_BACKENDS: dict[str, frozenset[str]] = {
    "fake": frozenset({"qubex", "fake"}),
}

_loaded_backends: set[str] = set()


def ensure_backend_tasks_loaded(backend: str) -> None:
    """Register the built-in and custom tasks of ``backend`` once per process.

    Concurrent callers wait for the first one, and a backend counts as loaded only after its
    built-in imports, custom tasks and fake routing have all finished.
    """
    if backend in _loaded_backends:
        return
    with TASK_LOAD_LOCK:
        if backend in _loaded_backends:
            return
        for package in _BUILTIN_TASK_PACKAGES.get(backend, ()):
            importlib.import_module(package)
        load_custom_tasks(backends=_CUSTOM_TASK_BACKENDS.get(backend, frozenset({backend})))
        if backend == "fake":
            from qdash.workflow.calibtasks.fake import route_qubex_tasks_to_fake_backend

            route_qubex_tasks_to_fake_backend()
        _loaded_backends.add(backend)
